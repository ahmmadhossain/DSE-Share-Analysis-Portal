"""Price seasonality for one share or index: how each calendar month moved, year by year.

For every year shown, each month's value is the change from the previous year's last close to that month's last close
(so January is the January return itself and December is the whole year's return). The year's base is the last close
of the year before; for the first stored year it is the first close of that year. A month with no trades keeps the
previous month's close, and the current year stops at the last stored month.

The summary picks the best month: the one with the highest average month-on-month return over the years shown, with
how many of those years it was positive in ("consistency"). Prices are the stored, back-adjusted daily closes, so bonus
and rights issues do not show up as falls."""

from __future__ import annotations

import sqlite3

import pandas as pd

from . import analysis, market

MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
MIN_YEARS, MAX_YEARS = 1, 15


def _r(x) -> float | None:
    return None if x is None or pd.isna(x) else round(float(x), 2)


def seasonality(conn: sqlite3.Connection, symbol: str, years: int = 5) -> dict:
    if not MIN_YEARS <= years <= MAX_YEARS:
        raise ValueError(f"years must be between {MIN_YEARS} and {MAX_YEARS}")
    if conn.execute("SELECT 1 FROM tickers WHERE symbol=?", (symbol,)).fetchone() is None:
        raise analysis.UnknownSymbol(symbol)
    rows = conn.execute(
        "SELECT substr(datetime,1,10) AS d, close FROM ohlcv WHERE symbol=? AND timeframe='D' AND close > 0 ORDER BY datetime",
        (symbol,),
    ).fetchall()
    if not rows:
        raise market.NoMarketData(f"no daily bars for {symbol}")

    daily = pd.Series([float(r["close"]) for r in rows], index=pd.to_datetime([r["d"] for r in rows]))
    month_end = daily.groupby(daily.index.to_period("M")).last()
    # Fill months without trades with the previous close (only between the first and last stored month).
    month_end = month_end.reindex(pd.period_range(month_end.index[0], month_end.index[-1], freq="M")).ffill()
    first_close = daily.groupby(daily.index.year).first()

    all_years = sorted(month_end.index.year.unique())
    shown = all_years[-years:]
    out_years = []
    monthly_by_year: dict[int, list[float | None]] = {}
    for y in shown:
        prev = month_end[month_end.index.year == y - 1]
        base = float(prev.iloc[-1]) if len(prev) else float(first_close[y])
        cur = month_end[month_end.index.year == y]
        closes: list[float | None] = [None] * 12
        for p, c in cur.items():
            closes[p.month - 1] = float(c)
        cumulative, monthly, before = [], [], base
        for c in closes:
            if c is None:
                cumulative.append(None)
                monthly.append(None)
                continue
            cumulative.append(_r((c / base - 1) * 100))
            monthly.append(_r((c / before - 1) * 100))
            before = c
        monthly_by_year[y] = monthly
        last_month = max(i for i, c in enumerate(closes) if c is not None) + 1
        out_years.append(
            {
                "year": int(y),
                "base_close": round(base, 4),
                "cumulative_pct": cumulative,
                "monthly_pct": monthly,
                "months_stored": last_month,
                "year_change_pct": cumulative[last_month - 1],
            }
        )

    month_stats = []
    for i, name in enumerate(MONTHS):
        vals = [monthly_by_year[y][i] for y in shown if monthly_by_year[y][i] is not None]
        month_stats.append(
            {
                "month": i + 1,
                "name": name,
                "avg_pct": _r(sum(vals) / len(vals)) if vals else None,
                "positive_years": sum(v > 0 for v in vals),
                "years": len(vals),
            }
        )
    ranked = [m for m in month_stats if m["avg_pct"] is not None]
    best = max(ranked, key=lambda m: m["avg_pct"]) if ranked else None
    worst = min(ranked, key=lambda m: m["avg_pct"]) if ranked else None
    return {
        "symbol": symbol,
        "as_of": str(daily.index[-1].date()),
        "years_requested": years,
        "years_shown": len(shown),
        "years_available": len(all_years),
        "months": list(MONTHS),
        "years": out_years,
        "month_stats": month_stats,
        "best_month": best,
        "worst_month": worst,
    }
