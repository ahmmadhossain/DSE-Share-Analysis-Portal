"""StockChartBD free read-only API client (daily history).

Endpoint used: <base>?endpoint=history&symbol=GP&limit=100  (provider limit: 120 requests/hour per IP).
The response layout was NOT verified when this was written (the site blocks automated reads), so parsing is tolerant
and fails with a message listing the keys it saw. Adjust ALIASES below once you have looked at a real response.
Check the provider's terms/attribution rules before publishing an app that uses its data."""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque

import pandas as pd

from dse_core.db.validation import Bar

log = logging.getLogger("backend.stockchartbd")
SOURCE = "stockchartbd"
ALIASES = {
    "datetime": ("date", "datetime", "time", "trading_date", "trade_date"),
    "open": ("open", "o", "open_price"),
    "high": ("high", "h", "high_price"),
    "low": ("low", "l", "low_price"),
    "close": ("close", "c", "close_price", "ltp"),
    "volume": ("volume", "vol", "v", "total_volume"),
}
LIST_KEYS = ("data", "history", "rows", "results", "prices")


class SourceError(RuntimeError):
    pass


class RateLimited(SourceError):
    pass


class RateBudget:
    """Sliding one-hour window so we never exceed the provider's per-IP limit."""

    def __init__(self, max_per_hour: int):
        self.max, self.stamps = max_per_hour, deque()

    def take(self) -> None:
        now = time.monotonic()
        while self.stamps and now - self.stamps[0] > 3600:
            self.stamps.popleft()
        if len(self.stamps) >= self.max:
            wait = int(3600 - (now - self.stamps[0])) // 60 + 1
            raise RateLimited(f"hourly request budget ({self.max}) used up; try again in about {wait} min")
        self.stamps.append(now)


def _pick(row: dict, field: str):
    for k in ALIASES[field]:
        for key in (k, k.upper(), k.capitalize()):
            if key in row and row[key] not in (None, ""):
                return row[key]
    return None


def parse_history(symbol: str, payload) -> list[Bar]:
    rows = payload
    if isinstance(payload, dict):
        if payload.get("error"):
            raise SourceError(f"provider error: {payload['error']}")
        rows = next((payload[k] for k in LIST_KEYS if isinstance(payload.get(k), list)), None)
    if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
        raise SourceError(
            "unexpected response: no list of price rows found "
            f"(top-level: {sorted(payload) if isinstance(payload, dict) else type(payload).__name__})"
        )
    bars = []
    for r in rows:
        vals = {f: _pick(r, f) for f in ALIASES}
        if any(v is None for v in vals.values()):
            missing = [f for f, v in vals.items() if v is None]
            raise SourceError(f"row is missing {missing}; keys seen: {sorted(r)}. Update ALIASES in stockchartbd.py.")
        try:
            dt = pd.to_datetime(vals["datetime"]).strftime("%Y-%m-%d")
            nums = {f: float(str(vals[f]).replace(",", "")) for f in ("open", "high", "low", "close", "volume")}
        except (ValueError, TypeError) as exc:
            raise SourceError(f"unparsable value in row {r}: {exc}") from exc
        bars.append(Bar(symbol, "D", dt, nums["open"], nums["high"], nums["low"], nums["close"], nums["volume"], SOURCE))
    return sorted(bars, key=lambda b: b.datetime)


class StockChartBDClient:
    def __init__(self, base_url: str, hourly_budget: int = 100, timeout: float = 15.0):
        self.base_url, self.timeout, self.budget = base_url, timeout, RateBudget(hourly_budget)

    def fetch_history(self, symbol: str, limit: int = 500) -> list[Bar]:
        self.budget.take()
        url = f"{self.base_url}?{urllib.parse.urlencode({'endpoint': 'history', 'symbol': symbol, 'limit': limit})}"
        req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "dse-signal-portal/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # nosec B310
                payload = json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                raise RateLimited("provider answered 429 (rate limit)") from exc
            raise SourceError(f"HTTP {exc.code} from provider") from exc
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise SourceError(f"provider unreachable or returned invalid JSON: {exc}") from exc
        return parse_history(symbol, payload)
