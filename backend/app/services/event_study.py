"""How a share's price and volume reacted to its own announcements: a simple, transparent event study.

For each stored announcement (company_news) of a share:
  day 0      the first trading day on or after the publication date; a disclosure timed at or after the 14:30 close
             counts from the next trading day.
  return     daily close-to-close return from the stored, corporate-action adjusted daily bars.
  abnormal   return minus the market's return that day (market-adjusted model). The market is the DSEX index when it
             is stored (00DSEX), otherwise the equal-weighted average return of all stored shares.
  CAR(h)     cumulative abnormal return over trading days 0..h-1, for h in HORIZONS (1, 3, 5, 10).
  norm       the estimation window, trading days -60..-6: the standard deviation of the abnormal return (for a
             t-value, CAR / (sd x sqrt(h))) and the average volume (abnormal volume = average volume over 0..h-1 / it).
  run-up     CAR over days -5..-1 (does the price move before the news?).

Per event type the reactions are averaged (mean and median CAR, share of positive reactions, a cross-sectional
t-value). This measures association only: other news, the market mood and thin trading all move prices too, so a
reaction is not proof that the announcement caused it."""

from __future__ import annotations

import sqlite3
import threading
from datetime import date, timedelta

import numpy as np
import pandas as pd

from dse_core.db import repository as repo

from .dse_company import EVENT_TYPES

HORIZONS = (1, 3, 5, 10)
EST_START, EST_END = -60, -6
MIN_EST_DAYS = 20
RUNUP_DAYS = 5
MARKET_SYMBOL = "00DSEX"
CLOSE_TIME = "14:30"
STUDY_TYPES = tuple(t for t in EVENT_TYPES if t != "notice")  # 'notice' is mostly fund NAVs and routine bulletins
DISCLAIMER = (
    "Correlation is not causation: a price move around an announcement may come from other news, the whole market or "
    "thin trading. Past reactions do not predict future ones. This is decision support, not investment advice."
)

_cache: dict = {}
_cache_lock = threading.Lock()


class NoEvents(LookupError):
    pass


def _r(x, nd: int = 3):
    if x is None:
        return None
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return None if not np.isfinite(x) else round(x, nd)


# ------------------------------------------------------------------------------------------------ market return
def market_returns(conn: sqlite3.Connection) -> tuple[pd.Series, str]:
    """Daily market return by date (ISO string) and a description of the proxy used. Cached per newest stored day."""
    last = repo.last_daily_date(conn)
    with _cache_lock:
        hit = _cache.get("market")
        if hit and hit[0] == last:
            return hit[1], hit[2]
    idx = repo.fetch_ohlcv(conn, MARKET_SYMBOL, "D")
    if len(idx) >= 100:
        s = idx.set_index(idx["datetime"].astype(str))["close"].pct_change()
        label = "DSEX index (00DSEX)"
    else:
        df = pd.read_sql_query(
            "SELECT symbol, datetime, close FROM ohlcv WHERE timeframe='D' AND symbol NOT LIKE '00%' ORDER BY symbol, datetime", conn
        )
        if df.empty:
            s, label = pd.Series(dtype=float), "none (raw returns)"
        else:
            df["ret"] = df.groupby("symbol")["close"].pct_change().clip(-0.5, 0.5)
            s = df.groupby(df["datetime"].astype(str))["ret"].mean()
            label = "equal-weighted average of all stored shares"
    with _cache_lock:
        _cache["market"] = (last, s, label)
    return s, label


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


# ---------------------------------------------------------------------------------------------- per-event maths
def day_zero(dates: np.ndarray, published_date: str, published_time: str | None = None) -> int | None:
    i = int(np.searchsorted(dates, published_date, side="left"))
    if published_time and published_time >= CLOSE_TIME and i < len(dates) and dates[i] == published_date:
        i += 1
    return i if i < len(dates) else None


def reactions(prices: pd.DataFrame, market: pd.Series, events: list[dict], horizons=HORIZONS) -> list[dict]:
    """One row per event with day 0, run-up, CAR / raw return / abnormal volume / t-value per horizon (in %)."""
    if prices.empty:
        return [dict(e, status="no prices") for e in events]
    dates = prices["datetime"].astype(str).to_numpy()
    close = prices["close"].to_numpy(dtype=float)
    vol = prices["volume"].to_numpy(dtype=float)
    ret = np.r_[np.nan, close[1:] / close[:-1] - 1]
    mkt = market.reindex(dates).to_numpy(dtype=float) if len(market) else np.zeros(len(dates))
    ar = ret - np.nan_to_num(mkt, nan=0.0)
    out = []
    for e in events:
        row = dict(e)
        i0 = day_zero(dates, e["published_date"], e.get("published_time"))
        row["day0"] = dates[i0] if i0 is not None else None
        if i0 is None:
            row["status"] = "pending"  # no trading day stored after the announcement yet
            out.append(row)
            continue
        est = slice(max(1, i0 + EST_START), max(1, i0 + EST_END + 1))
        est_ar, est_vol = ar[est], vol[est]
        est_ar = est_ar[np.isfinite(est_ar)]
        if len(est_ar) < MIN_EST_DAYS:
            row["status"] = "too little history before the event"
            out.append(row)
            continue
        sd = float(np.std(est_ar, ddof=1)) or np.nan
        vbase = float(np.mean(est_vol)) if len(est_vol) else np.nan
        row["status"] = "ok"
        row["price_before"] = _r(close[i0 - 1], 4) if i0 >= 1 else None
        row["runup"] = _r(np.nansum(ar[max(1, i0 - RUNUP_DAYS) : i0]) * 100)
        row["sd_daily"] = _r(sd * 100)
        for h in horizons:
            end = i0 + h - 1
            if end >= len(dates) or i0 < 1:
                row.update({f"car_{h}": None, f"ret_{h}": None, f"abvol_{h}": None, f"t_{h}": None})
                continue
            car = float(np.nansum(ar[i0 : end + 1]))
            row[f"car_{h}"] = _r(car * 100)
            row[f"ret_{h}"] = _r((close[end] / close[i0 - 1] - 1) * 100)
            row[f"abvol_{h}"] = _r(np.mean(vol[i0 : end + 1]) / vbase if vbase and np.isfinite(vbase) else None, 2)
            row[f"t_{h}"] = _r(car / (sd * np.sqrt(h)) if np.isfinite(sd) else None, 2)
        out.append(row)
    return out


def summarize(rows: list[dict], key, horizons=HORIZONS, labels: dict | None = None) -> list[dict]:
    """Average reaction per group. `key` is a column name or a function of the row (None leaves the row out)."""
    groups: dict[str, list[dict]] = {}
    for r in rows:
        if r.get("status") != "ok":
            continue
        g = key(r) if callable(key) else r.get(key)
        if g is not None:
            groups.setdefault(g, []).append(r)
    out = []
    for g, rs in groups.items():
        item = {"group": g, "label": (labels or {}).get(g, g), "events": len(rs), "horizons": {}}
        for h in horizons:
            v = np.array([r[f"car_{h}"] for r in rs if r.get(f"car_{h}") is not None], dtype=float)
            av = np.array([r[f"abvol_{h}"] for r in rs if r.get(f"abvol_{h}") is not None], dtype=float)
            n = len(v)
            t = float(v.mean() / (v.std(ddof=1) / np.sqrt(n))) if n >= 2 and v.std(ddof=1) > 0 else None
            item["horizons"][str(h)] = {
                "n": n,
                "mean_car": _r(v.mean()) if n else None,
                "median_car": _r(np.median(v)) if n else None,
                "pct_positive": _r((v > 0).mean() * 100, 1) if n else None,
                "t_stat": _r(t, 2),
                "significant": bool(t is not None and abs(t) >= 1.96 and n >= 5),
                "mean_abnormal_volume": _r(av.mean(), 2) if len(av) else None,
            }
        out.append(item)
    return sorted(out, key=lambda x: -x["events"])


def _eps_direction(r: dict):
    if r.get("event_type") != "earnings" or r.get("eps") is None or r.get("eps_prev") is None:
        return None
    return "EPS up" if r["eps"] > r["eps_prev"] else ("EPS down" if r["eps"] < r["eps_prev"] else "EPS unchanged")


def summaries(rows: list[dict], horizons=HORIZONS) -> dict:
    return {
        "by_type": summarize(rows, "event_type", horizons, EVENT_TYPES),
        "earnings_by_eps_change": summarize(rows, _eps_direction, horizons),
        "by_sentiment": summarize(rows, lambda r: r.get("sentiment_label") if r.get("event_type") not in ("notice",) else None, horizons),
    }


# ------------------------------------------------------------------------------------------------- entry points
EVENT_COLUMNS = (
    "id, symbol, published_date, published_time, category, event_type, title, body, record_date, cash_dividend_pct, "
    "stock_dividend_pct, eps, eps_prev, nav, sentiment, sentiment_label"
)


def _events(conn, symbol: str | None, types, since: str | None) -> list[dict]:
    where, params = ["1=1"], []
    if symbol:
        where.append("symbol=?")
        params.append(symbol)
    if types:
        where.append(f"event_type IN ({','.join('?' * len(types))})")
        params += list(types)
    if since:
        where.append("published_date>=?")
        params.append(since)
    sql = f"SELECT {EVENT_COLUMNS} FROM company_news WHERE {' AND '.join(where)} ORDER BY published_date, published_time"  # nosec B608
    return [dict(r) for r in conn.execute(sql, params)]


def _check(horizons, types) -> tuple[tuple[int, ...], list[str] | None]:
    hs = tuple(sorted({int(h) for h in (horizons or HORIZONS)}))
    if not hs or hs[0] < 1 or hs[-1] > 60:
        raise ValueError("horizons must be between 1 and 60 trading days")
    bad = [t for t in types or [] if t not in EVENT_TYPES]
    if bad:
        raise ValueError(f"unknown event type(s) {bad}; use {list(EVENT_TYPES)}")
    return hs, list(types) if types else None


def symbol_events(conn: sqlite3.Connection, symbol: str, horizons=HORIZONS, types=None, since: str | None = None) -> dict:
    hs, types = _check(horizons, types)
    events = _events(conn, symbol, types, since)
    prices = repo.fetch_ohlcv(conn, symbol, "D")
    mkt, label = market_returns(conn)
    rows = reactions(prices, mkt, events, hs)
    rows.sort(key=lambda r: (r["published_date"], r.get("published_time") or ""), reverse=True)
    return {
        "symbol": symbol,
        "horizons": list(hs),
        "market_proxy": label,
        "method": {"estimation_window": [EST_START, EST_END], "runup_days": RUNUP_DAYS, "close_time": CLOSE_TIME},
        "events": rows,
        "counts": {s: sum(1 for r in rows if r.get("status") == s) for s in {r.get("status") for r in rows}},
        **summaries(rows, hs),
        "disclaimer": DISCLAIMER,
    }


def market_study(
    conn: sqlite3.Connection, horizons=HORIZONS, types=None, since: str | None = None, symbols: list[str] | None = None
) -> dict:
    """The same event study pooled over every share (or the given ones) with stored announcements. Cached until the
    news, the prices or the arguments change."""
    hs, types = _check(horizons, types or list(STUDY_TYPES))
    since = since or (date.today() - timedelta(days=3 * 365)).isoformat()
    sig = conn.execute("SELECT COUNT(*), MAX(fetched_at) FROM company_news").fetchone()
    key = ("study", tuple(sig), repo.last_daily_date(conn), hs, tuple(types), since, tuple(sorted(symbols or [])))
    with _cache_lock:
        if key in _cache:
            return _cache[key]
    known = {r[0] for r in conn.execute("SELECT DISTINCT symbol FROM ohlcv WHERE timeframe='D' AND symbol NOT LIKE '00%'")}
    events = [e for e in _events(conn, None, types, since) if e["symbol"] in known and (not symbols or e["symbol"] in symbols)]
    mkt, label = market_returns(conn)
    rows = []
    by_symbol: dict[str, list[dict]] = {}
    for e in events:
        by_symbol.setdefault(e["symbol"], []).append(e)
    for sym, evs in by_symbol.items():
        rows += reactions(repo.fetch_ohlcv(conn, sym, "D"), mkt, evs, hs)
    ok = [r for r in rows if r.get("status") == "ok"]
    top = sorted((r for r in ok if r.get(f"car_{hs[-1]}") is not None), key=lambda r: r[f"car_{hs[-1]}"])
    slim = lambda r: {
        k: r.get(k)
        for k in ("symbol", "published_date", "event_type", "title", "sentiment_label", "day0", f"car_{hs[-1]}", f"abvol_{hs[-1]}")
    }  # noqa: E731
    out = {
        "since": since,
        "horizons": list(hs),
        "event_types": types,
        "market_proxy": label,
        "symbols": len(by_symbol),
        "events": len(rows),
        "events_measured": len(ok),
        **summaries(rows, hs),
        "largest_gains": [slim(r) for r in top[::-1][:10]],
        "largest_falls": [slim(r) for r in top[:10]],
        "disclaimer": DISCLAIMER,
    }
    with _cache_lock:
        if len(_cache) > 50:
            _cache.clear()
        _cache[key] = out
    return out
