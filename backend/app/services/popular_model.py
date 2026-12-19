"""Picks the model for LLM_MODEL=auto, so the portal follows the provider's catalog without a code change.

Two rules (LLM_AUTO_STRATEGY):
- "popular": the most used model. The public rankings page (LLM_POPULAR_MODEL_URL, by default Cheaper Inference's model
  rankings by token volume over LLM_POPULAR_MODEL_PERIOD) is read and models are tried in rank order.
- "cheap_efficient": the cheapest of the LLM_AUTO_TOP_N most used models, using the public catalog's prices
  (LLM_MODEL_CATALOG_URL; blended price = 3 parts input to 1 part output). Popularity is the quality filter: only models
  that many people already use are considered. Free models (no guaranteed capacity), models without tool use or
  structured output, with less than LLM_AUTO_MIN_CONTEXT tokens of context, or due to be retired are skipped.

Under either rule a candidate is used only if the key's own `GET {base}/models` lists it and it passes a quick live
check (`probe`: one tool call and one JSON answer, each within a normal token budget). The check catches models that
spend the whole budget on hidden reasoning and answer nothing. At most LLM_AUTO_MAX_PROBES candidates are checked.

The pick is cached in memory and in a small JSON file next to the database and looked up again once a day. Nothing here
ever raises into the caller: on any failure the last good pick is kept, or LLM_POPULAR_MODEL_FALLBACK is used. The key
is only sent to LLM_BASE_URL, never to the rankings page or the catalog.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import urllib.request
from datetime import UTC, datetime

log = logging.getLogger("backend.llm.popular")

AUTO_VALUES = frozenset({"auto", "popular"})
PERIODS = ("24h", "7d", "30d")
STRATEGIES = ("popular", "cheap_efficient")
REQUIRED_FEATURES = ("tool-use", "structured-output")
MAX_PAGE_BYTES = 5_000_000
RETRY_AFTER_FAILURE_S = 3600.0  # a failed lookup is tried again after an hour, not on every call
MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$")
_RANK_RE = re.compile(r'\{\s*"rank"\s*:\s*(\d+)\s*,\s*"id"\s*:\s*"([^"]{1,128})"')


def is_auto(name: str | None) -> bool:
    return (name or "").strip().lower() in AUTO_VALUES


def parse_rankings(html: str, period: str = "24h") -> list[str]:
    """Model ids in rank order for one period, from the data embedded in the rankings page ([] when not found)."""
    text = html.replace('\\\\\\"', '"').replace('\\"', '"')  # the data sits in an escaped script string
    start = re.search(rf'"{re.escape(period)}"\s*:\s*\{{\s*"generatedAt"', text)
    models_at = re.compile(r'"models"\s*:\s*\[').search(text, start.end()) if start else None
    if not models_at:
        return []
    end = text.find("]", models_at.end())
    segment = text[models_at.end() : end if end > 0 else None]
    ranked = sorted(((int(r), mid) for r, mid in _RANK_RE.findall(segment)), key=lambda x: x[0])
    out: list[str] = []
    for _, mid in ranked:
        if MODEL_ID_RE.match(mid) and mid not in out:
            out.append(mid)
    return out


def blended_price(entry: dict) -> float | None:
    """USD per million tokens, 3 parts input to 1 part output (a research run reads far more than it writes)."""
    try:
        return (3 * float(entry["input_per_million"]) + float(entry["output_per_million"])) / 4
    except (KeyError, TypeError, ValueError):
        return None


def eligible(entry: dict, min_context: int) -> str | None:
    """Why a catalog entry cannot serve the fund manager, or None when it can."""
    features = entry.get("features") or []
    if entry.get("model_type", "text") != "text":
        return "not a text model"
    if entry.get("is_free"):
        return "free tier (no guaranteed capacity)"
    if entry.get("available_until"):
        return "due to be retired"
    missing = [f for f in REQUIRED_FEATURES if f not in features]
    if missing:
        return "no " + ", ".join(missing)
    if int(entry.get("context_length") or 0) < min_context:
        return "context too short"
    if blended_price(entry) is None:
        return "no price"
    return None


def _get(url: str, timeout: float, headers: dict | None = None) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "dse-portal/2", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # nosec B310 (https enforced by the caller)
        return resp.read(MAX_PAGE_BYTES)


class PopularModelPicker:
    """`current()` returns the model to use for LLM_MODEL=auto; it never raises."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        source_url: str,
        fallback: str,
        period: str = "24h",
        refresh_s: float = 86400.0,
        cache_path: str | None = None,
        timeout: float = 20.0,
        strategy: str = "popular",
        catalog_url: str = "",
        top_n: int = 10,
        max_probes: int = 3,
        min_context: int = 128_000,
        probe=None,
    ):
        self.base_url, self._key = base_url.rstrip("/"), api_key
        self.source_url, self.fallback = source_url, fallback
        self.period = period if period in PERIODS else "24h"
        self.refresh_s, self.cache_path, self.timeout = refresh_s, cache_path, timeout
        self.strategy = strategy if strategy in STRATEGIES else "popular"
        self.catalog_url, self.top_n, self.max_probes, self.min_context = catalog_url, max(1, top_n), max(1, max_probes), min_context
        self.probe = probe  # model id -> None when it works, else the reason it does not
        self._lock = threading.Lock()
        self._state: dict = {"model": None, "checked_at": 0.0, "next_check": 0.0}
        self._load_cache()

    def __repr__(self) -> str:  # never show the key
        return f"PopularModelPicker(strategy={self.strategy!r}, period={self.period!r}, fallback={self.fallback!r})"

    # -- lookups (overridden in tests) --
    def fetch_ranking(self) -> list[str]:
        if not self.source_url.startswith("https://"):
            raise ValueError("LLM_POPULAR_MODEL_URL must be an https:// address")
        return parse_rankings(_get(self.source_url, self.timeout).decode("utf-8", errors="replace"), self.period)

    def fetch_catalog(self) -> dict[str, dict]:
        if not self.catalog_url.startswith("https://"):
            raise ValueError("LLM_MODEL_CATALOG_URL must be an https:// address")
        body = json.loads(_get(self.catalog_url, self.timeout))
        items = (body.get("models") or body.get("data") or []) if isinstance(body, dict) else body
        return {str(m["id"]): m for m in items if isinstance(m, dict) and m.get("id")}

    def fetch_available(self) -> set[str]:
        body = json.loads(_get(self.base_url + "/models", self.timeout, {"Authorization": f"Bearer {self._key}"}))
        items = (body.get("data") or body.get("models") or []) if isinstance(body, dict) else body
        return {str(m.get("id")) for m in items if isinstance(m, dict) and m.get("id")}

    # -- cache --
    def _load_cache(self) -> None:
        if not self.cache_path:
            return
        try:
            with open(self.cache_path, encoding="utf-8") as fh:
                saved = json.load(fh)
        except (OSError, ValueError):
            return
        if (
            isinstance(saved, dict)
            and saved.get("source_url") == self.source_url
            and saved.get("period") == self.period
            and saved.get("strategy", "popular") == self.strategy
            and MODEL_ID_RE.match(str(saved.get("model") or ""))
        ):
            checked = float(saved.get("checked_at") or 0)
            self._state = {**saved, "checked_at": checked, "next_check": checked + self.refresh_s}

    def _save_cache(self) -> None:
        if not self.cache_path:
            return
        try:
            os.makedirs(os.path.dirname(self.cache_path) or ".", exist_ok=True)
            tmp = self.cache_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({k: v for k, v in self._state.items() if k != "next_check"}, fh)
            os.replace(tmp, self.cache_path)
        except OSError as exc:
            log.warning("could not save the popular model cache: %s", exc)

    # -- public --
    def candidates(self, ranking: list[str], available: set[str]) -> tuple[list[dict], list[str]]:
        """Models to try in order, each {"id", "rank", ...}, and why others were skipped."""
        skipped: list[str] = []
        ranked = [{"id": mid, "rank": i + 1} for i, mid in enumerate(ranking)]
        if self.strategy == "cheap_efficient":
            catalog = self.fetch_catalog()
            out = []
            for c in ranked[: self.top_n]:
                entry = catalog.get(c["id"])
                why = "not in the public catalog" if entry is None else eligible(entry, self.min_context)
                if why:
                    skipped.append(f"{c['id']}: {why}")
                    continue
                out.append(
                    {
                        **c,
                        "price_per_m": round(blended_price(entry), 6),
                        "input_per_m": float(entry["input_per_million"]),
                        "output_per_m": float(entry["output_per_million"]),
                    }
                )
            ranked = sorted(out, key=lambda c: (c["price_per_m"], c["rank"]))
        usable = []
        for c in ranked:
            if c["id"] in available:
                usable.append(c)
            else:
                skipped.append(f"{c['id']}: not available to this key")
        return usable, skipped

    def refresh(self) -> str:
        """Pick the model now. Keeps the last good pick (or the fallback) on any failure."""
        now = time.time()
        skipped: list[str] = []
        try:
            ranking = self.fetch_ranking()
            if not ranking:
                raise ValueError("no ranking found on the page (format changed?)")
            available = self.fetch_available()
            if not available:
                raise ValueError("the provider's model list is empty")
            usable, skipped = self.candidates(ranking, available)
            pick = None
            for c in usable[: self.max_probes]:
                why = self.probe(c["id"]) if self.probe else None
                if why:
                    skipped.append(f"{c['id']}: failed the live check ({why})")
                    continue
                pick = c
                break
            if pick is None:
                raise ValueError("no candidate passed: " + "; ".join(skipped[-self.max_probes :] or ["none eligible"]))
            self._state = {
                "model": pick["id"],
                "pick": pick,
                "skipped": skipped[:20],
                "checked_at": now,
                "next_check": now + self.refresh_s,
                "source_url": self.source_url,
                "period": self.period,
                "strategy": self.strategy,
                "error": None,
            }
            self._save_cache()
            log.info("auto model (%s, %s): %s", self.strategy, self.period, pick)
        except Exception as exc:  # noqa: BLE001 - a failed lookup must never break the AI features
            self._state = {
                **self._state,
                "next_check": now + RETRY_AFTER_FAILURE_S,
                "error": str(exc)[:300],
                "skipped": skipped[:20],
            }
            log.warning("auto model lookup failed (%s); using %s", exc, self._state.get("model") or self.fallback)
        return self._state.get("model") or self.fallback

    def current(self) -> str:
        with self._lock:
            if time.time() >= self._state.get("next_check", 0):
                return self.refresh()
            return self._state.get("model") or self.fallback

    def info(self) -> dict:
        s = self._state
        checked = s.get("checked_at") or 0
        return {
            "model": s.get("model") or self.fallback,
            "strategy": self.strategy,
            "from_ranking": bool(s.get("model")),
            "pick": s.get("pick"),
            "skipped": s.get("skipped") or [],
            "fallback": self.fallback,
            "source_url": self.source_url,
            "period": self.period,
            "checked_at": datetime.fromtimestamp(checked, UTC).isoformat() if checked else None,
            "last_error": s.get("error"),
        }


def from_settings(settings, probe=None) -> PopularModelPicker:
    cache = os.path.join(os.path.dirname(settings.DB_PATH) or ".", "popular_model.json")
    return PopularModelPicker(
        settings.LLM_BASE_URL,
        settings.LLM_API_KEY,
        settings.LLM_POPULAR_MODEL_URL,
        settings.LLM_POPULAR_MODEL_FALLBACK,
        period=settings.LLM_POPULAR_MODEL_PERIOD,
        refresh_s=settings.LLM_POPULAR_MODEL_REFRESH_H * 3600,
        cache_path=cache,
        strategy=settings.LLM_AUTO_STRATEGY,
        catalog_url=settings.LLM_MODEL_CATALOG_URL,
        top_n=settings.LLM_AUTO_TOP_N,
        max_probes=settings.LLM_AUTO_MAX_PROBES,
        min_context=settings.LLM_AUTO_MIN_CONTEXT,
        probe=probe,
    )
