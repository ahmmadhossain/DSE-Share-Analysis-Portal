"""Shared test data for the market tools: a small, fully predictable database (no fixture file needed)."""

import sqlite3

import numpy as np
import pandas as pd

from dse_core.db import get_connection, init_db
from dse_core.db import repository as repo

AS_OF = "2025-03-31"


def _bars(symbol: str, closes: np.ndarray, volumes: np.ndarray, days: pd.DatetimeIndex) -> list[tuple]:
    rows = []
    for d, c, v in zip(days, closes, volumes):
        c = round(float(c), 2)
        rows.append((symbol, d.strftime("%Y-%m-%d"), c, c * 1.01, c * 0.99, c, float(v), None, None, "dse"))
    return rows


def build_db() -> sqlite3.Connection:
    """Three shares over ~15 months of business days ending AS_OF:
    RISE (Bank, A): steady climb, +5% on the last day.  FALL (Bank, B): steady decline.
    FLAT (Pharma, A): flat at 50, then a 5x volume spike on the last day. Plus OLD, which stopped trading a day early."""
    c = get_connection(":memory:")
    init_db(c)
    days = pd.bdate_range(end=AS_OF, periods=320)
    n = len(days)
    for sym, sector, cat in (
        ("RISE", "Bank", "A"),
        ("FALL", "Bank", "B"),
        ("FLAT", "Pharmaceuticals & Chemicals", "A"),
        ("OLD", "Bank", "A"),
    ):
        repo.upsert_ticker_meta(c, sym, sector, cat, "EQ")
    rise = np.linspace(10, 40, n)
    rise[-1] = rise[-2] * 1.05
    vol = np.full(n, 1000.0)
    spike = vol.copy()
    spike[-1] = 5000
    rows = _bars("RISE", rise, vol, days) + _bars("FALL", np.linspace(80, 20, n), vol, days) + _bars("FLAT", np.full(n, 50.0), spike, days)
    rows += _bars("OLD", np.full(n - 1, 30.0), vol[:-1], days[:-1])
    repo.bulk_upsert_daily(c, rows)
    return c
