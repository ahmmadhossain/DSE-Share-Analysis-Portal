"""OHLC checks applied before rows reach SQLite (schema CHECK constraints are the backstop)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class Bar:
    symbol: str
    timeframe: str
    datetime: str
    open: float
    high: float
    low: float
    close: float
    volume: float
    source: str


def validate_bar(b: Bar) -> str | None:
    """None if valid, else a short rejection reason."""
    if b.timeframe not in ("M", "W", "D", "H"):
        return "bad_timeframe"
    try:
        datetime.fromisoformat(b.datetime)
    except ValueError:
        return "bad_datetime"
    if min(b.open, b.high, b.low, b.close) <= 0:
        return "non_positive_price"
    if b.volume < 0:
        return "negative_volume"
    if b.high < b.low:
        return "high_below_low"
    if b.high < max(b.open, b.close) or b.low > min(b.open, b.close):
        return "ohlc_inconsistent"
    return None
