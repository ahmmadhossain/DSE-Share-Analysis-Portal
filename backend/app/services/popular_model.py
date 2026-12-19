"""Finds the provider's most popular model, so LLM_MODEL=auto follows it without a code change.

The source is a public rankings page (LLM_POPULAR_MODEL_URL, by default Cheaper Inference's model rankings, ranked by
token volume). The page embeds its ranking as data ({"rank": 1, "id": "..."}); the model ranked first for
LLM_POPULAR_MODEL_PERIOD (24h, 7d or 30d) is used, but only after it is found in the key's own `GET {base}/models`
list. The pick is cached in memory and in a small JSON file next to the database and looked up again once a day.

Nothing here ever raises into the caller: when the page cannot be read, its format changes, the ranked model is not
available to the key or the model list cannot be read, the last good pick is kept, or LLM_POPULAR_MODEL_FALLBACK is
used. The key is only sent to LLM_BASE_URL, never to the rankings page.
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
    ):
        self.base_url, self._key = base_url.rstrip("/"), api_key
        self.source_url, self.fallback = source_url, fallback
        self.period = period if period in PERIODS else "24h"
        self.refresh_s, self.cache_path, self.timeout = refresh_s, cache_path, timeout
        self._lock = threading.Lock()
        self._state: dict = {"model": None, "checked_at": 0.0, "next_check": 0.0}
        self._load_cache()

    def __repr__(self) -> str:  # never show the key
        return f"PopularModelPicker(source={self.source_url!r}, period={self.period!r}, fallback={self.fallback!r})"

    # -- lookups (overridden in tests) --
    def fetch_ranking(self) -> list[str]:
        if not self.source_url.startswith("https://"):
            raise ValueError("LLM_POPULAR_MODEL_URL must be an https:// address")
        return parse_rankings(_get(self.source_url, self.timeout).decode("utf-8", errors="replace"), self.period)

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
    def refresh(self) -> str:
        """Look the most popular model up now. Keeps the last good pick (or the fallback) on any failure."""
        now = time.time()
        try:
            ranking = self.fetch_ranking()
            if not ranking:
                raise ValueError("no ranking found on the page (format changed?)")
            available = self.fetch_available()
            if not available:
                raise ValueError("the provider's model list is empty")
            top = ranking[0]
            if top not in available:
                raise ValueError(f"the most popular model {top!r} is not available to this key")
            self._state = {
                "model": top,
                "checked_at": now,
                "next_check": now + self.refresh_s,
                "source_url": self.source_url,
                "period": self.period,
                "error": None,
            }
            self._save_cache()
            log.info("most popular model (%s): %s", self.period, top)
        except Exception as exc:  # noqa: BLE001 - a failed lookup must never break the AI features
            self._state = {**self._state, "next_check": now + RETRY_AFTER_FAILURE_S, "error": str(exc)[:200]}
            log.warning("popular model lookup failed (%s); using %s", exc, self._state.get("model") or self.fallback)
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
            "from_ranking": bool(s.get("model")),
            "fallback": self.fallback,
            "source_url": self.source_url,
            "period": self.period,
            "checked_at": datetime.fromtimestamp(checked, UTC).isoformat() if checked else None,
            "last_error": s.get("error"),
        }


def from_settings(settings) -> PopularModelPicker:
    cache = os.path.join(os.path.dirname(settings.DB_PATH) or ".", "popular_model.json")
    return PopularModelPicker(
        settings.LLM_BASE_URL,
        settings.LLM_API_KEY,
        settings.LLM_POPULAR_MODEL_URL,
        settings.LLM_POPULAR_MODEL_FALLBACK,
        period=settings.LLM_POPULAR_MODEL_PERIOD,
        refresh_s=settings.LLM_POPULAR_MODEL_REFRESH_H * 3600,
        cache_path=cache,
    )
