"""Market overview built only from the stored DSE daily bars: top movers, breadth, most traded, volume spikes, new
52-week highs/lows and period returns. The snapshot it rests on is shared with the sector and screener modules.

Everything starts from one snapshot table (one row per active, tradable share) that is computed from the last
~400 calendar days of daily bars and cached until the newest trading day, its row count, any price adjustment or a
new signal changes it."""

from __future__ import annotations

import sqlite3
import threading
from datetime import date, timedelta

import numpy as np
import pandas as pd

from dse_core.db import repository as repo
from dse_core.indicators import rsi

from . import data_summary

LOOKBACK_DAYS = 400  # enough for the 365-day return and the 52-week range
RETURN_PERIODS = {"7d": 7, "30d": 30, "90d": 90, "365d": 365}
VOLUME_AVG_BARS = 20
UNCHANGED_TOLERANCE_PCT = 0.005

ROW_COLUMNS = [
    "symbol",
    "name",
    "sector",
    "category",
    "last_date",
    "close",
    "high",
    "low",
    "prev_close",
    "change",
    "change_pct",
    "volume",
    "turnover_bdt",
    "rel_volume",
    "rsi14",
    "high_52w",
    "low_52w",
    "pct_from_52w_high",
    "pct_from_52w_low",
    "ret_7d",
    "ret_30d",
    "ret_90d",
    "ret_365d",
    "signal",
    "signal_score",
    "signal_confidence",
]

_CACHE: dict[str, tuple] = {}
_LOCK = threading.Lock()
_BUILD_LOCK = threading.Lock()


class NoMarketData(LookupError):
    pass


# --------------------------------------------------------------------------------------------- helpers
def clean(v):
    if v is None or v is pd.NA:
        return None
    if isinstance(v, (np.floating, float)):
        return None if np.isnan(v) else round(float(v), 4)
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.bool_,)):
        return bool(v)
    return v


def records(df: pd.DataFrame, columns: list[str] | None = None) -> list[dict]:
    cols = [c for c in (columns or ROW_COLUMNS) if c in df.columns]
    return [{c: clean(v) for c, v in zip(cols, row)} for row in df[cols].itertuples(index=False, name=None)]


def median(s: pd.Series):
    s = s.dropna()
    return clean(s.median()) if len(s) else None


def pct(a, b):
    return (a / b - 1.0) * 100.0


def _signature(conn: sqlite3.Connection, as_of: str) -> tuple:
    day = conn.execute("SELECT COUNT(*), ROUND(SUM(close), 2) FROM ohlcv WHERE timeframe='D' AND datetime=?", (as_of,)).fetchone()
    adj = conn.execute("SELECT COUNT(*), MAX(detected_at) FROM price_adjustments").fetchone()
    # The stored full-market scan marks a finished set of signals; final_signals alone changes row by row while the
    # background scan writes it, which would rebuild the snapshot on every request during the scan.
    sig = (
        conn.execute("SELECT scan_id, computed_at FROM signal_scans LIMIT 1").fetchone()
        or conn.execute("SELECT MAX(computed_at), COUNT(*) FROM final_signals").fetchone()
    )
    meta = conn.execute("SELECT COUNT(*), SUM(is_active), MAX(updated_at) FROM tickers").fetchone()
    return (as_of, *tuple(day), *tuple(adj), *tuple(sig), *tuple(meta))


def clear_cache() -> None:
    with _LOCK:
        _CACHE.clear()


# --------------------------------------------------------------------------------------------- snapshot
def snapshot(conn: sqlite3.Connection) -> tuple[str, pd.DataFrame]:
    """(as_of, one row per active tradable share). Raises NoMarketData on an empty database."""
    as_of = repo.last_daily_date(conn)
    if not as_of:
        raise NoMarketData("no DSE daily data loaded yet")
    key = _signature(conn, as_of)
    with _LOCK:
        hit = _CACHE.get("snapshot")
    if hit and hit[0] == key:
        return as_of, hit[1]
    with _BUILD_LOCK:  # single-flight: one build, concurrent requests wait for it
        with _LOCK:
            hit = _CACHE.get("snapshot")
        if hit and hit[0] == key:
            return as_of, hit[1]
        df = _build_snapshot(conn, as_of)
        with _LOCK:
            _CACHE["snapshot"] = (key, df)
        return as_of, df


def _latest_signals(conn: sqlite3.Connection) -> pd.DataFrame:
    return pd.read_sql_query(
        """SELECT f.symbol, f.action AS signal, f.score AS signal_score, f.confidence AS signal_confidence
           FROM final_signals f JOIN (SELECT symbol, MAX(datetime) AS d FROM final_signals GROUP BY symbol) m
             ON m.symbol=f.symbol AND m.d=f.datetime
           GROUP BY f.symbol""",
        conn,
    )


def _build_snapshot(conn: sqlite3.Connection, as_of: str) -> pd.DataFrame:
    meta = pd.DataFrame(data_summary.list_tickers(conn, tradable_only=True))
    if meta.empty:
        return pd.DataFrame(columns=ROW_COLUMNS)
    meta = meta[["symbol", "name", "sector", "category"]]
    start = (date.fromisoformat(as_of[:10]) - timedelta(days=LOOKBACK_DAYS)).isoformat()
    bars = pd.read_sql_query(
        "SELECT symbol, datetime, high, low, close, volume FROM ohlcv WHERE timeframe='D' AND datetime>=? ORDER BY symbol, datetime",
        conn,
        params=(start,),
    )
    bars = bars[bars["symbol"].isin(meta["symbol"])]
    if bars.empty:
        return pd.DataFrame(columns=ROW_COLUMNS)
    bars["day"] = bars["datetime"].str[:10]
    g = bars.groupby("symbol", sort=False)

    last = g.tail(1).set_index("symbol")
    prev = g.nth(-2).set_index("symbol")
    out = pd.DataFrame(index=last.index)
    out["last_date"] = last["day"]
    out["close"] = last["close"]
    out["high"] = last["high"]
    out["low"] = last["low"]
    out["volume"] = last["volume"]
    out["prev_close"] = prev["close"].reindex(out.index)
    out["change"] = out["close"] - out["prev_close"]
    out["change_pct"] = pct(out["close"], out["prev_close"])
    out["turnover_bdt"] = out["close"] * out["volume"]

    # relative volume: today's volume against the average of the VOLUME_AVG_BARS sessions before it
    hist = bars[bars.groupby("symbol").cumcount(ascending=False) > 0]
    avg_vol = hist.groupby("symbol").tail(VOLUME_AVG_BARS).groupby("symbol")["volume"].mean()
    out["rel_volume"] = out["volume"] / avg_vol.reindex(out.index).replace(0, np.nan)

    year_ago = (date.fromisoformat(as_of[:10]) - timedelta(days=365)).isoformat()
    yr = bars[bars["day"] > year_ago].groupby("symbol")
    out["high_52w"] = yr["high"].max().reindex(out.index)
    out["low_52w"] = yr["low"].min().reindex(out.index)
    out["pct_from_52w_high"] = pct(out["close"], out["high_52w"])
    out["pct_from_52w_low"] = pct(out["close"], out["low_52w"])

    for label, days in RETURN_PERIODS.items():
        cutoff = (date.fromisoformat(as_of[:10]) - timedelta(days=days)).isoformat()
        base = bars[bars["day"] <= cutoff].groupby("symbol")["close"].last()
        out[f"ret_{label}"] = pct(out["close"], base.reindex(out.index))

    out["rsi14"] = g["close"].apply(lambda s: rsi(s.reset_index(drop=True)).iloc[-1] if len(s) > 14 else np.nan)

    out = out.reset_index().merge(meta, on="symbol", how="left")
    out = out.merge(_latest_signals(conn), on="symbol", how="left")
    return out[ROW_COLUMNS].reset_index(drop=True)


# --------------------------------------------------------------------------------------------- overview
def overview(conn: sqlite3.Connection, top: int = 10) -> dict:
    as_of, snap = snapshot(conn)
    today = snap[snap["last_date"] == as_of[:10]]
    moved = today.dropna(subset=["change_pct"])
    up = int((moved["change_pct"] > UNCHANGED_TOLERANCE_PCT).sum())
    down = int((moved["change_pct"] < -UNCHANGED_TOLERANCE_PCT).sum())
    prev = conn.execute("SELECT MAX(datetime) FROM ohlcv WHERE timeframe='D' AND datetime<?", (as_of,)).fetchone()[0]
    # shares whose intraday high (low) on the last session set the 52-week high (low)
    at_high = today[today["high"] >= today["high_52w"]]
    at_low = today[today["low"] <= today["low_52w"]]
    mover_cols = ["symbol", "name", "sector", "category", "close", "change", "change_pct", "volume", "turnover_bdt"]
    range_cols = ["symbol", "sector", "close", "change_pct", "high_52w", "low_52w", "pct_from_52w_high", "pct_from_52w_low"]

    def ranked(col: str, ascending: bool, frame: pd.DataFrame = moved) -> list[dict]:
        return records(frame.dropna(subset=[col]).sort_values(col, ascending=ascending).head(top), mover_cols + [col])

    returns = {}
    for label in RETURN_PERIODS:
        col = f"ret_{label}"
        valid = snap.dropna(subset=[col])
        cols = ["symbol", "sector", "close", col]
        returns[label] = {
            "best": records(valid.sort_values(col, ascending=False).head(top), cols),
            "worst": records(valid.sort_values(col).head(top), cols),
            "median_pct": median(valid[col]),
        }
    return {
        "as_of": as_of,
        "previous_date": prev,
        "universe": int(len(snap)),
        "traded": int(len(today)),
        "breadth": {"advancers": up, "decliners": down, "unchanged": int(len(moved) - up - down)},
        "turnover_bdt": clean(today["turnover_bdt"].sum()),
        "volume": clean(today["volume"].sum()),
        "gainers": ranked("change_pct", False),
        "losers": ranked("change_pct", True),
        "most_traded": ranked("turnover_bdt", False, today),
        "most_volume": ranked("volume", False, today),
        "volume_spikes": records(
            today[today["rel_volume"] >= 2].sort_values("rel_volume", ascending=False).head(top), mover_cols + ["rel_volume"]
        ),
        "at_52w_high": records(at_high.sort_values("change_pct", ascending=False).head(top), range_cols),
        "at_52w_low": records(at_low.sort_values("change_pct").head(top), range_cols),
        "at_52w_high_count": int(len(at_high)),
        "at_52w_low_count": int(len(at_low)),
        "returns": returns,
    }
