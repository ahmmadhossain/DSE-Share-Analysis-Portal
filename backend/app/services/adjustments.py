"""Corporate-action factors from price_adjustments, for showing unadjusted prices and restating trades.

Stored daily bars are back-adjusted: bars dated before an ex-date were multiplied by that action's ratio (volume divided
by it). The factor of a date is the product of the ratios of every ex-date after it, so dividing an adjusted price by
the factor gives the price that was actually traded that day. Only actions recorded by the DSE updater can be undone;
history that already arrived back-adjusted in dse_data.csv stays as it is."""

from __future__ import annotations

import sqlite3

import numpy as np
import pandas as pd

PRICE_COLS = ("open", "high", "low", "close")


def load(conn: sqlite3.Connection, symbol: str) -> list[tuple[str, float]]:
    """[(ex_date, ratio)] for one symbol, oldest first."""
    rows = conn.execute("SELECT ex_date, ratio FROM price_adjustments WHERE symbol=? ORDER BY ex_date", (symbol,)).fetchall()
    return [(r[0], float(r[1])) for r in rows]


def factor_at(adjs: list[tuple[str, float]], day: str) -> float:
    """Product of the ratios of every ex-date after `day` (1.0 when nothing happened since)."""
    f = 1.0
    for ex, ratio in adjs:
        if ex > day[:10]:
            f *= ratio
    return f


def factors(dates: pd.Series | list, adjs: list[tuple[str, float]]) -> np.ndarray:
    days = pd.Series(dates, dtype="object").astype(str).str[:10]
    out = np.ones(len(days))
    for ex, ratio in adjs:
        out[(days < ex).to_numpy()] *= ratio
    return out


def unadjust(df: pd.DataFrame, adjs: list[tuple[str, float]], date_col: str = "datetime") -> pd.DataFrame:
    """Copy of `df` with prices as actually traded. Volume is scaled back the opposite way."""
    if not adjs or df.empty:
        return df.copy()
    f = factors(df[date_col], adjs)
    out = df.copy()
    for c in PRICE_COLS:
        if c in out:
            out[c] = (out[c] / f).round(4)
    if "volume" in out:
        out["volume"] = (out["volume"] * f).round()
    return out
