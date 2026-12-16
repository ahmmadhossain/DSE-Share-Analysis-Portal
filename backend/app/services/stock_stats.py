"""Per-share statistics for the stock page: last session, 52-week range, period returns and liquidity, on adjusted
prices or (adjusted=False) on the prices actually traded."""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta

import numpy as np

from dse_core.db import repository as repo

from . import adjustments, market


def symbol_stats(conn: sqlite3.Connection, symbol: str, adjusted: bool = True) -> dict:
    df = repo.fetch_ohlcv(conn, symbol, "D")
    if df.empty:
        raise market.NoMarketData(f"no daily bars for {symbol}")
    adjs = adjustments.load(conn, symbol)
    if not adjusted:
        df = adjustments.unadjust(df, adjs)
    df = df.assign(day=df["datetime"].str[:10])
    last, as_of = df.iloc[-1], df["day"].iloc[-1]
    prev_close = df["close"].iloc[-2] if len(df) > 1 else np.nan
    year_ago = (date.fromisoformat(as_of) - timedelta(days=365)).isoformat()
    yr = df[df["day"] > year_ago]
    hi, lo = yr.loc[yr["high"].idxmax()], yr.loc[yr["low"].idxmin()]
    rng = hi["high"] - lo["low"]
    rets = {}
    for label, days in {**market.RETURN_PERIODS, "ytd": None}.items():
        cutoff = f"{as_of[:4]}-01-01" if days is None else (date.fromisoformat(as_of) - timedelta(days=days)).isoformat()
        base = df[df["day"] < cutoff] if days is None else df[df["day"] <= cutoff]
        rets[label] = market.clean(market.pct(last["close"], base["close"].iloc[-1])) if len(base) else None
    m30 = df[df["day"] > (date.fromisoformat(as_of) - timedelta(days=30)).isoformat()]
    row = conn.execute("SELECT name, sector, category FROM tickers WHERE symbol=?", (symbol,)).fetchone()
    return {
        "symbol": symbol,
        "name": row["name"] if row else None,
        "sector": row["sector"] if row else None,
        "category": row["category"] if row else None,
        "adjusted": adjusted,
        "as_of": as_of,
        "close": market.clean(last["close"]),
        "prev_close": market.clean(prev_close),
        "change": market.clean(last["close"] - prev_close),
        "change_pct": market.clean(market.pct(last["close"], prev_close)),
        "day_range": [market.clean(last["low"]), market.clean(last["high"])],
        "volume": market.clean(last["volume"]),
        "high_52w": market.clean(hi["high"]),
        "high_52w_date": hi["day"],
        "low_52w": market.clean(lo["low"]),
        "low_52w_date": lo["day"],
        "pct_from_52w_high": market.clean(market.pct(last["close"], hi["high"])),
        "pct_from_52w_low": market.clean(market.pct(last["close"], lo["low"])),
        "position_in_52w_range_pct": market.clean((last["close"] - lo["low"]) / rng * 100) if rng > 0 else None,
        "returns_pct": rets,
        "avg_volume_30d": market.clean(m30["volume"].mean()),
        "avg_turnover_30d_bdt": market.clean((m30["close"] * m30["volume"]).mean()),
        "all_time_high": market.clean(df["high"].max()),
        "first_date": df["day"].iloc[0],
        "bars": int(len(df)),
        "adjustments": [{"ex_date": ex, "ratio": round(r, 6)} for ex, r in adjs],
    }
