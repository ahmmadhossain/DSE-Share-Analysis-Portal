"""Read side of the company data: the news timeline and a share's financial summary set against its price."""

from __future__ import annotations

import calendar
import json
import sqlite3
from datetime import date

import numpy as np
import pandas as pd

from dse_core.db import repository as repo

from . import company_data
from .dse_company import EVENT_TYPES
from .event_study import DISCLAIMER, EVENT_COLUMNS, _r

MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}


class NoCompanyData(LookupError):
    pass


def news(
    conn: sqlite3.Connection,
    symbol: str | None = None,
    event_types: list[str] | None = None,
    since: str | None = None,
    until: str | None = None,
    search: str | None = None,
    sentiment: str | None = None,
    limit: int = 200,
) -> dict:
    bad = [t for t in event_types or [] if t not in EVENT_TYPES]
    if bad:
        raise ValueError(f"unknown event type(s) {bad}; use {list(EVENT_TYPES)}")
    if sentiment and sentiment not in ("positive", "negative", "neutral"):
        raise ValueError("sentiment must be positive, negative or neutral")
    where, params = ["1=1"], []
    if symbol:
        where.append("symbol=?")
        params.append(symbol)
    if event_types:
        where.append(f"event_type IN ({','.join('?' * len(event_types))})")
        params += event_types
    if since:
        where.append("published_date>=?")
        params.append(since)
    if until:
        where.append("published_date<=?")
        params.append(until)
    if search:
        where.append("(title LIKE ? OR body LIKE ? OR symbol LIKE ?)")
        params += [f"%{search.strip()}%"] * 3
    if sentiment:
        where.append("sentiment_label=?")
        params.append(sentiment)
    w = " AND ".join(where)
    total = conn.execute(f"SELECT COUNT(*) FROM company_news WHERE {w}", params).fetchone()[0]  # nosec B608
    rows = conn.execute(
        f"""SELECT {EVENT_COLUMNS}, fetched_at FROM company_news WHERE {w}
            ORDER BY published_date DESC, COALESCE(published_time, '') DESC LIMIT ?""",  # nosec B608
        [*params, limit],
    ).fetchall()
    return {
        "count": total,
        "returned": len(rows),
        "items": [dict(r) for r in rows],
        "event_types": EVENT_TYPES,
        "sentiment_note": "Sentiment is a simple keyword score (EPS change for results), not a language model.",
    }


def _fy_end(year: int, year_end: str | None) -> str:
    month = MONTHS.get((year_end or "").strip().lower(), 12)
    return date(year, month, calendar.monthrange(year, month)[1]).isoformat()


def _close_on(dates: np.ndarray, close: np.ndarray, day: str) -> tuple[str, float] | None:
    i = int(np.searchsorted(dates, day, side="right")) - 1
    if i < 0 or (len(dates) and day > dates[-1] and (pd.Timestamp(day) - pd.Timestamp(dates[-1])).days > 20):
        return None
    return dates[i], float(close[i])


def _pearson(a: list, b: list) -> tuple[float | None, int]:
    pairs = [(x, y) for x, y in zip(a, b) if x is not None and y is not None]
    if len(pairs) < 4:
        return None, len(pairs)
    x, y = np.array(pairs, dtype=float).T
    if x.std() == 0 or y.std() == 0:
        return None, len(pairs)
    return _r(np.corrcoef(x, y)[0, 1], 2), len(pairs)


def financials(conn: sqlite3.Connection, symbol: str) -> dict:
    prof = conn.execute("SELECT * FROM company_profile WHERE symbol=?", (symbol,)).fetchone()
    years = [dict(r) for r in conn.execute("SELECT * FROM company_financials WHERE symbol=? ORDER BY year", (symbol,))]
    divs = [dict(r) for r in conn.execute("SELECT * FROM company_dividends WHERE symbol=? ORDER BY year DESC", (symbol,))]
    if not prof and not years:
        raise NoCompanyData(f"no company data for {symbol} yet: refresh it from the DSE company page")
    prof = dict(prof) if prof else {"symbol": symbol}
    share_pattern = json.loads(prof.pop("share_pattern_json", None) or "null")
    interim = json.loads(prof.pop("interim_json", None) or "null")

    px = repo.fetch_ohlcv(conn, symbol, "D")
    dates = px["datetime"].astype(str).to_numpy() if not px.empty else np.array([], dtype=str)
    close = px["close"].to_numpy(dtype=float) if not px.empty else np.array([])
    rows, prev = [], None
    for y in years:
        end = _fy_end(y["year"], prof.get("year_end"))
        at = _close_on(dates, close, end) if len(dates) else None
        nxt = _close_on(dates, close, str(pd.Timestamp(end) + pd.DateOffset(years=1))[:10]) if at else None
        row = {
            "year": y["year"],
            "fy_end": end,
            "eps": y["eps"],
            "nav": y["nav"],
            "profit_mn": y["profit_mn"],
            "pe_dse": _r(y["pe"], 2),
            "dividend": y["dividend_text"],
            "dividend_yield": y["dividend_yield"],
            "price_fy_end": _r(at[1], 2) if at else None,
            "eps_growth_pct": _r((y["eps"] / prev["eps"] - 1) * 100, 1)
            if prev and prev.get("eps") and prev["eps"] > 0 and y["eps"] is not None
            else None,
            "price_return_fy_pct": None,
            "price_return_next_12m_pct": _r((nxt[1] / at[1] - 1) * 100, 1) if at and nxt and nxt[0] > at[0] else None,
        }
        if at and rows and rows[-1]["price_fy_end"]:
            row["price_return_fy_pct"] = _r((at[1] / rows[-1]["price_fy_end"] - 1) * 100, 1)
        rows.append(row)
        prev = y

    last_close = float(close[-1]) if len(close) else None
    last_eps = next((y["eps"] for y in reversed(years) if y["eps"]), prof.get("eps"))
    last_nav = prof.get("nav") or next((y["nav"] for y in reversed(years) if y["nav"]), None)
    last_cash = next((d["cash_pct"] for d in divs if d["cash_pct"] is not None), None)
    face = prof.get("face_value") or 10.0
    corr_fy, n_fy = _pearson([r["eps_growth_pct"] for r in rows], [r["price_return_fy_pct"] for r in rows])
    corr_next, n_next = _pearson([r["eps_growth_pct"] for r in rows], [r["price_return_next_12m_pct"] for r in rows])
    quarterly = [
        dict(r)
        for r in conn.execute(
            """SELECT published_date, title, eps, eps_prev, nav FROM company_news
               WHERE symbol=? AND event_type IN ('earnings','dividend') AND eps IS NOT NULL ORDER BY published_date""",
            (symbol,),
        )
    ]
    return {
        "symbol": symbol,
        "profile": prof,
        "freshness": company_data.symbol_freshness(conn, symbol),
        "current": {
            "price": _r(last_close, 2),
            "price_date": dates[-1] if len(dates) else None,
            "pe": _r(last_close / last_eps, 2) if last_close and last_eps and last_eps > 0 else None,
            "pb": _r(last_close / last_nav, 2) if last_close and last_nav and last_nav > 0 else None,
            "dividend_yield_pct": _r(last_cash * face / 100 / last_close * 100, 2) if last_close and last_cash is not None else None,
            "basis": "our latest stored close with the latest audited EPS, NAV per share and cash dividend",
        },
        "annual": rows,
        "dividends": divs,
        "interim": interim,
        "share_pattern": share_pattern,
        "results_from_announcements": quarterly,
        "correlation": {
            "eps_growth_vs_fy_return": {"r": corr_fy, "n": n_fy},
            "eps_growth_vs_next_12m_return": {"r": corr_next, "n": n_next},
            "note": "Pearson correlation over the years stored (needs at least 4); with so few points it is only indicative.",
        },
        "price_note": "Prices are our stored daily closes, adjusted for bonus and rights issues, so returns are comparable across years.",
        "disclaimer": DISCLAIMER,
    }
