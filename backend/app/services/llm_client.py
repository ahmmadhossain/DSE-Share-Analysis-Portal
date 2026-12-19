"""Small, provider-agnostic client for a hosted language model (used only by the AI fund manager).

Base URL, model and key come from the environment (LLM_BASE_URL, LLM_MODEL, LLM_API_KEY); nothing is hard-coded and the
key is never logged or put in an error message. The default protocol is the widely supported OpenAI-style
`POST {base}/chat/completions` with function tools; another provider only needs another class with the same `chat()`.

The rest of the portal never depends on this module: without a key the fund manager reports "not configured".
"""

from __future__ import annotations

import json
import logging
import random
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Protocol

from . import popular_model

log = logging.getLogger("backend.llm")

RETRY_STATUS = frozenset({408, 409, 425, 429, 500, 502, 503, 504, 520, 522, 524, 529})


class LLMError(RuntimeError):
    """The model could not be reached or refused the request. `retryable` is False for auth/permission/bad-request errors."""

    def __init__(self, message: str, status: int | None = None, retryable: bool = False):
        super().__init__(message)
        self.status, self.retryable = status, retryable


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict
    raw_arguments: str = ""


@dataclass
class LLMReply:
    content: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float | None = None  # as reported by the provider, when it reports it
    finish_reason: str | None = None
    message: dict = field(default_factory=dict)  # the assistant message to send back in the next turn
    model: str | None = None  # the model that answered


class LLMClient(Protocol):
    model: str

    def chat(
        self, messages: list[dict], tools: list[dict] | None = None, max_tokens: int = 2000, tool_choice=None, role: str = "final"
    ) -> LLMReply: ...


def _parse_arguments(raw) -> dict:
    if isinstance(raw, dict):
        return raw
    try:
        out = json.loads(raw or "{}")
    except ValueError:
        return {"_invalid_json": str(raw)[:200]}
    return out if isinstance(out, dict) else {"_invalid_json": str(raw)[:200]}


def parse_reply(body: dict) -> LLMReply:
    """OpenAI-style chat completion -> LLMReply (also used by the tests)."""
    choices = body.get("choices") or []
    if not choices:
        raise LLMError("the model returned no choices")
    msg = choices[0].get("message") or {}
    calls = [
        ToolCall(
            id=str(c.get("id") or f"call_{i}"),
            name=str((c.get("function") or {}).get("name", "")),
            arguments=_parse_arguments((c.get("function") or {}).get("arguments")),
            raw_arguments=str((c.get("function") or {}).get("arguments") or ""),
        )
        for i, c in enumerate(msg.get("tool_calls") or [])
    ]
    usage = body.get("usage") or {}
    cost = usage.get("cost")
    try:
        cost = float(cost) if cost is not None else None
    except (TypeError, ValueError):
        cost = None
    message = {"role": "assistant", "content": msg.get("content") or ""}
    if msg.get("tool_calls"):
        message["tool_calls"] = msg["tool_calls"]
    return LLMReply(
        content=msg.get("content") or "",
        tool_calls=calls,
        prompt_tokens=int(usage.get("prompt_tokens") or 0),
        completion_tokens=int(usage.get("completion_tokens") or 0),
        cost_usd=cost,
        finish_reason=choices[0].get("finish_reason"),
        message=message,
    )


class OpenAICompatibleClient:
    """`POST {base_url}/chat/completions` with Bearer auth, retries with exponential backoff on 429/5xx and timeouts."""

    def __init__(self, base_url: str, api_key: str, model: str, timeout: float = 90.0, retries: int = 3, backoff_s: float = 2.0):
        if not api_key:
            raise LLMError("LLM_API_KEY is not set")
        if not base_url.startswith("https://") and not base_url.startswith("http://localhost"):
            raise LLMError("LLM_BASE_URL must be an https:// address")
        self.base_url, self._key, self.model = base_url.rstrip("/"), api_key, model
        self.timeout, self.retries, self.backoff_s = timeout, retries, backoff_s

    def __repr__(self) -> str:  # never show the key
        return f"OpenAICompatibleClient(base_url={self.base_url!r}, model={self.model!r})"

    def _post(self, payload: dict) -> dict:
        req = urllib.request.Request(
            self.base_url + "/chat/completions",
            data=json.dumps(payload).encode(),
            method="POST",
            headers={"Authorization": f"Bearer {self._key}", "Content-Type": "application/json", "User-Agent": "dse-portal/2"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # nosec B310
                return json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:300]
            try:
                detail = json.loads(detail).get("error", {}).get("message", detail)
            except (ValueError, AttributeError):
                pass
            err = LLMError(f"LLM API error {exc.code}: {detail}", exc.code, exc.code in RETRY_STATUS)
            err.retry_after = exc.headers.get("Retry-After") if exc.headers else None
            raise err from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise LLMError(f"LLM API unreachable: {getattr(exc, 'reason', exc)}", retryable=True) from None
        except ValueError:
            raise LLMError("LLM API returned something that is not JSON", retryable=True) from None

    def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        max_tokens: int = 2000,
        tool_choice=None,
        role: str = "final",
        model: str | None = None,
    ) -> LLMReply:
        payload: dict = {"model": model or self.model, "messages": messages, "max_tokens": max_tokens}
        if tools:
            payload["tools"] = tools
            if tool_choice:
                payload["tool_choice"] = tool_choice
        attempt = 0
        while True:
            try:
                out = parse_reply(self._post(payload))
                out.model = payload["model"]
                return out
            except LLMError as exc:
                attempt += 1
                if not exc.retryable or attempt > self.retries:
                    raise
                wait = self.backoff_s * 2 ** (attempt - 1) + random.uniform(0, 0.5)  # nosec B311
                ra = getattr(exc, "retry_after", None)
                if ra and str(ra).isdigit():
                    wait = max(wait, min(float(ra), 30.0))
                log.warning("LLM call failed (%s); retry %s/%s in %.1fs", exc, attempt, self.retries, wait)
                time.sleep(wait)


# Errors that mean "this model is not available to this key" (not a bad key, not a bad request): try the next model.
MODEL_UNAVAILABLE = frozenset({403, 404})


class ModelRouter:
    """Picks the model per role and falls back to the next configured model when one is unavailable.

    role "research": the tool-calling steps (shortlisting, reading data) -> LLM_RESEARCH_MODEL, default LLM_MODEL.
    role "final": the report the user reads -> LLM_MODEL.
    `auto` (or `popular`) in any of them means the provider's most popular model, looked up once a day.
    Then LLM_FALLBACK_MODELS in order, when the chosen model is not allowed for the key (403/404) or keeps failing
    (5xx/timeouts after the retries); research falls back to LLM_MODEL first. A wrong key (401) or a bad request (400) does not fall back."""

    def __init__(
        self,
        base: OpenAICompatibleClient,
        final_model: str,
        research_model: str = "",
        fallbacks: list[str] | None = None,
        picker=None,
    ):
        self.base, self.picker = base, picker
        self._final, self._research = final_model, research_model or final_model
        self.fallbacks = [m for m in (fallbacks or []) if m]
        self._dead: set[str] = set()  # models that answered 403/404 in this process

    def _resolve(self, name: str) -> str:
        """`auto`/`popular`: the provider's most popular model (services/popular_model.py), else the name as given."""
        if self.picker is not None and popular_model.is_auto(name):
            return self.picker.current()
        return name

    @property
    def final_model(self) -> str:
        return self._resolve(self._final)

    @property
    def research_model(self) -> str:
        return self._resolve(self._research)

    @property
    def model(self) -> str:
        final, research = self.final_model, self.research_model
        return final if research == final else f"{final} (research: {research})"

    def __repr__(self) -> str:
        return f"ModelRouter(model={self.model!r}, fallbacks={self.fallbacks!r})"

    def chain(self, role: str) -> list[str]:
        final = self.final_model
        first = [self.research_model, final] if role == "research" else [final]
        out = []
        for m in [*first, *(self._resolve(f) for f in self.fallbacks)]:
            if m not in out and m not in self._dead:
                out.append(m)
        return out or first[:1]

    def chat(self, messages, tools=None, max_tokens: int = 2000, tool_choice=None, role: str = "final") -> LLMReply:
        last: LLMError | None = None
        for m in self.chain(role):
            try:
                return self.base.chat(messages, tools, max_tokens, tool_choice, model=m)
            except LLMError as exc:
                last = exc
                if exc.status in MODEL_UNAVAILABLE:
                    self._dead.add(m)
                elif not exc.retryable:  # 401 wrong key, 400 bad request: another model will not help
                    raise
                log.warning("model %s unavailable (%s); trying the next one", m, exc)
        raise last or LLMError("no model configured")


PROBE_TOOL = {
    "type": "function",
    "function": {
        "name": "get_price",
        "description": "Latest close price of a DSE share",
        "parameters": {"type": "object", "properties": {"symbol": {"type": "string"}}, "required": ["symbol"]},
    },
}


def probe_model(base: OpenAICompatibleClient, model: str, max_tokens: int = 1500) -> str | None:
    """A quick live check before an auto-picked model is used: one tool call and one JSON answer, each within a normal
    token budget. Returns None when both work, else the reason. Costs a fraction of a cent."""
    try:
        r = base.chat(
            [{"role": "user", "content": "Use the get_price tool to look up the price of the share GP."}],
            [PROBE_TOOL],
            max_tokens,
            model=model,
        )
        if not any(c.name == "get_price" and str(c.arguments.get("symbol", "")).upper() == "GP" for c in r.tool_calls):
            return f"no get_price tool call (finish_reason {r.finish_reason})"
        r = base.chat(
            [{"role": "user", "content": 'Reply with only this JSON object and nothing else: {"ok": true}'}],
            max_tokens=max_tokens,
            model=model,
        )
        text = (r.content or "").strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
        try:
            if json.loads(text) != {"ok": True}:
                return "wrong JSON answer"
        except ValueError:
            return f"no JSON answer (finish_reason {r.finish_reason}, {len(text)} characters)"
    except LLMError as exc:
        return str(exc)[:150]
    return None


def from_settings(settings) -> ModelRouter | None:
    """The configured client, or None when LLM_API_KEY, LLM_BASE_URL or LLM_MODEL is empty (the feature is optional)."""
    if not (settings.LLM_API_KEY and settings.LLM_BASE_URL and settings.LLM_MODEL):
        return None
    base = OpenAICompatibleClient(settings.LLM_BASE_URL, settings.LLM_API_KEY, settings.LLM_MODEL, timeout=settings.LLM_TIMEOUT_S)
    names = [settings.LLM_MODEL, settings.LLM_RESEARCH_MODEL, *settings.LLM_FALLBACK_MODELS]
    picker = None
    if any(popular_model.is_auto(n) for n in names):
        checker = OpenAICompatibleClient(settings.LLM_BASE_URL, settings.LLM_API_KEY, "", timeout=60, retries=1)
        picker = popular_model.from_settings(settings, probe=lambda m: probe_model(checker, m))
    return ModelRouter(base, settings.LLM_MODEL, settings.LLM_RESEARCH_MODEL, settings.LLM_FALLBACK_MODELS, picker=picker)
