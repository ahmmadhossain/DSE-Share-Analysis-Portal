"""Price board: every active share's last session in one table (LTP, change, open/high/low, volume, value, trades),
with search, sector and category filters, a gainers/losers/unchanged/not-traded filter, and sorting.

It reuses the cached market snapshot (sector, category, close, previous close, change) and adds the session's open,
traded value and trade count from the stored daily bar. A share that did not trade in the newest session keeps its
last close and date, but its session fields (change, open, high, low, volume, value, trades) are empty."""

from __future__ import annotations

import sqlite3

import numpy as np
import pandas as pd

from . import market

STATUSES = ("all", "gainers", "losers", "unchanged", "not_traded")
SORT_COLUMNS = ("symbol", "close", "change", "change_pct", "open", "high", "low", "volume", "value_mn", "trades", "sector")
SESSION_FIELDS = ["open", "high", "low", "change", "change_pct", "volume", "value_mn", "trades"]

ROW_COLUMNS = [
    "symbol",
    "name",
    "sector",
    "category",
    "last_date",
    "status",
    "close",
    "prev_close",
    "change",
    "change_pct",
    "open",
    "high",
    "low",
    "volume",
    "value_mn",
    "trades",
]


def _session_extras(conn: sqlite3.Connection, as_of: str) -> pd.DataFrame:
    """Open, traded value (BDT mn) and trade count of the newest session's bars."""
    return pd.read_sql_query(
        "SELECT symbol, open, value AS stored_value_mn, trades FROM ohlcv WHERE timeframe='D' AND datetime=?", conn, params=(as_of,)
    )


def _status(change_pct: pd.Series, traded: pd.Series) -> pd.Series:
    tol = market.UNCHANGED_TOLERANCE_PCT
    out = pd.Series("unchanged", index=change_pct.index, dtype=object)
    out[change_pct > tol] = "gainers"
    out[change_pct < -tol] = "losers"
    out[~traded] = "not_traded"
    return out


def build(conn: sqlite3.Connection) -> tuple[str, pd.DataFrame]:
    """(as_of, one board row per active tradable share). Raises market.NoMarketData on an empty database."""
    as_of, snap = market.snapshot(conn)
    df = snap[["symbol", "name", "sector", "category", "last_date", "close", "prev_close", "change", "change_pct", "high", "low", "volume"]]
    df = df.merge(_session_extras(conn, as_of), on="symbol", how="left")
    traded = df["last_date"] == as_of[:10]
    # DSE day-end data carries the traded value; bulk-imported history does not, so estimate it as close x volume.
    df["value_mn"] = df["stored_value_mn"].where(df["stored_value_mn"].notna(), df["close"] * df["volume"] / 1e6)
    df["status"] = _status(df["change_pct"], traded)
    df.loc[~traded, SESSION_FIELDS] = np.nan
    df["trades"] = df["trades"].astype("Int64")
    return as_of, df[ROW_COLUMNS]


def warm(conn: sqlite3.Connection) -> None:
    """Build the board (and the market snapshot under it) now, so the first visitor after an update does not wait."""
    try:
        build(conn)
    except market.NoMarketData:
        pass


def _breadth(df: pd.DataFrame) -> dict:
    counts = df["status"].value_counts()
    return {"all": int(len(df)), **{s: int(counts.get(s, 0)) for s in STATUSES[1:]}}


def board(
    conn: sqlite3.Connection,
    search: str | None = None,
    sectors: list[str] | None = None,
    categories: list[str] | None = None,
    status: str = "all",
    sort: str = "symbol",
    descending: bool = False,
) -> dict:
    """Filtered, sorted price board. `breadth` counts the rows left after the search, sector and category filters
    (before the status filter), so it always explains the status choices; `totals` sum the rows returned."""
    if status not in STATUSES:
        raise ValueError(f"status must be one of {', '.join(STATUSES)}")
    if sort not in SORT_COLUMNS:
        raise ValueError(f"sort must be one of {', '.join(SORT_COLUMNS)}")
    as_of, df = build(conn)
    all_sectors = sorted(s for s in df["sector"].dropna().unique())
    all_categories = sorted(c for c in df["category"].dropna().unique())

    if search and search.strip():
        q = search.strip().lower()
        hay = df["symbol"].str.lower() + " " + df["name"].fillna("").str.lower() + " " + df["sector"].fillna("").str.lower()
        df = df[hay.str.contains(q, regex=False)]
    if sectors:
        df = df[df["sector"].isin(sectors)]
    if categories:
        df = df[df["category"].isin([c.upper() for c in categories])]
    breadth = _breadth(df)
    if status != "all":
        df = df[df["status"] == status]

    # Empty session fields always go last, whichever the direction; ties fall back to the symbol.
    keys = [sort] if sort == "symbol" else [sort, "symbol"]
    df = df.sort_values(keys, ascending=[not descending] + [True] * (len(keys) - 1), na_position="last", kind="mergesort")
    return {
        "as_of": as_of,
        "count": int(len(df)),
        "breadth": breadth,
        "totals": {
            "volume": market.clean(df["volume"].sum()),
            "value_mn": market.clean(df["value_mn"].sum()),
            "trades": int(df["trades"].sum()) if df["trades"].notna().any() else None,
        },
        "sectors": all_sectors,
        "categories": all_categories,
        "rows": market.records(df, ROW_COLUMNS),
    }
