"""Interactive chart data for one share: candles, indicator overlays and panels, plus the engines' own overlays (swing
points, Fibonacci levels, signal history, today's signal with its stop and targets).

Everything is computed with the same core functions the engines use (dse_core.indicators and structure; Fibonacci, signal
and plan from one engine run), on back-adjusted prices. With adjusted=False the candles and every price overlay are
divided by each bar's corporate-action factor, as on the analysis page, and volume is scaled back the other way. RSI,
MACD, Fibonacci levels and the risk plan stay as computed (levels and plan already sit on today's price scale). Only
Daily, Weekly and Monthly bars exist: the DSE data has no intraday history, so no Hourly view is offered."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterable

import numpy as np
import pandas as pd

from dse_core.config import ANALYSIS_BARS, get_config
from dse_core.db import repository as repo
from dse_core.indicators import bollinger, compute_indicators, ema, sma
from dse_core.structure import find_swings

from . import adjustments, analysis, market

CHART_TIMEFRAMES = ("D", "W", "M")
WARMUP_BARS = 300  # extra history before the first shown bar so long averages are already settled
MAX_PERIOD = 400


def _clean(x):
    return analysis._clean(x)


def _series(s: pd.Series) -> list:
    return [_clean(v) for v in s.tolist()]


def _periods(values: Iterable[int] | None, default: tuple[int, ...]) -> list[int]:
    out = sorted({int(p) for p in (default if values is None else values)})
    bad = [p for p in out if not 2 <= p <= MAX_PERIOD]
    if bad:
        raise ValueError(f"moving-average periods must be between 2 and {MAX_PERIOD}: {bad}")
    return out


def _engine_overlays(conn, symbol: str, tf: str, predictor, cfg: dict) -> tuple[dict | None, str | None]:
    """Fibonacci anchor/levels, market-structure state for `tf`, plus today's signal and risk plan (Daily context), from one
    engine run. Not persisted: the chart is read-only."""
    try:
        result = analysis.run_analysis(conn, symbol, predictor, cfg=cfg, persist=False)
    except ValueError as exc:
        return None, f"signal engine skipped: {exc}"
    out = {
        "signal": {
            "as_of": result["as_of"],
            "action": result["action"],
            "score": result["score"],
            "confidence": result["confidence"],
            "why": result["why"],
            "alignment": result["alignment"],
        },
        "plan": result["plan"],
        "fibonacci": None,
        "structure": None,
    }
    res = result["results"].get(tf)
    if res is None:
        return out, f"too few {tf} bars for the Fibonacci and structure engines"
    out["structure"] = {k: _clean(v) for k, v in res["state"].items()}
    if res["anchor"]:
        lv, dts = res["levels"].iloc[-1], res["df"]["datetime"].astype(str)
        out["fibonacci"] = {
            "anchor": {
                **res["anchor"],
                "low_date": dts.iloc[int(lv["last_low_idx"])],
                "high_date": dts.iloc[int(lv["last_high_idx"])],
            },
            "zone": res["zone"],
            "levels": [{**f, "price": round(float(f["price"]), 4)} for f in res["fib"]],
        }
    return out, None


def _signal_history(conn, symbol: str, bar_dates: pd.Series) -> list[dict]:
    """Stored final signals (from earlier analyses and scans) placed on the bar that contains their date."""
    rows = conn.execute(
        "SELECT datetime, action, score, confidence, entry_price, stop_loss FROM final_signals "
        "WHERE symbol=? AND context_timeframe='D' AND datetime>=? ORDER BY datetime",
        (symbol, bar_dates.iloc[0]),
    ).fetchall()
    days = bar_dates.str[:10].to_numpy()
    out = []
    for r in rows:
        i = int(np.searchsorted(days, str(r["datetime"])[:10], side="right")) - 1  # bars are keyed by their first day
        if i < 0:
            continue
        out.append(
            {
                "datetime": str(r["datetime"])[:10],
                "bar": bar_dates.iloc[i],
                "action": r["action"],
                "score": r["score"],
                "confidence": r["confidence"],
                "entry": r["entry_price"],
                "stop_loss": r["stop_loss"],
            }
        )
    return out


def chart(
    conn: sqlite3.Connection,
    symbol: str,
    timeframe: str = "D",
    limit: int = 500,
    adjusted: bool = True,
    sma_periods: Iterable[int] | None = None,
    ema_periods: Iterable[int] | None = None,
    bb_period: int = 20,
    bb_std: float = 2.0,
    engine: bool = True,
    predictor: Callable[[dict], dict | None] | None = None,
    cfg: dict | None = None,
) -> dict:
    if timeframe not in CHART_TIMEFRAMES:
        raise ValueError(f"timeframe must be one of {CHART_TIMEFRAMES} (no intraday DSE data is stored)")
    if not 2 <= bb_period <= MAX_PERIOD or not 0.5 <= bb_std <= 4:
        raise ValueError("bb_period must be 2-400 and bb_std 0.5-4")
    smas, emas = _periods(sma_periods, (50, 200)), _periods(ema_periods, (20, 50))
    cfg = cfg or get_config()
    if conn.execute("SELECT 1 FROM tickers WHERE symbol=?", (symbol,)).fetchone() is None:
        raise analysis.UnknownSymbol(symbol)
    full = analysis.fetch_bars(conn, symbol, timeframe)  # read-only: Weekly/Monthly derived in memory if needed
    if full.empty:
        raise market.NoMarketData(f"no {timeframe} bars for {symbol}")

    # Compute on at least the engine's own window so the EMAs, RSI and MACD match the analysis page.
    window = max(limit + WARMUP_BARS, ANALYSIS_BARS.get(timeframe) or len(full))
    df = full.tail(window).reset_index(drop=True)
    close = df["close"]
    ind = compute_indicators(df, cfg)
    bb = bollinger(close, bb_period, bb_std)
    avg = {f"sma{p}": sma(close, p) for p in smas} | {f"ema{p}": ema(close, p) for p in emas}

    shown = slice(max(0, len(df) - limit), len(df))
    view, ind = df.iloc[shown], ind.iloc[shown]
    dates = view["datetime"].astype(str).reset_index(drop=True)
    adjs = adjustments.load(conn, symbol)
    f = np.ones(len(view)) if adjusted else adjustments.factors(view["datetime"], adjs)

    def price(s: pd.Series) -> list:  # a price overlay, shown at traded prices when unadjusted
        return _series(s.iloc[shown] / f)

    sw = find_swings(df, cfg["structure"]["pivot_window"])
    sw = sw[sw["idx"] >= shown.start]
    swings = [
        {
            "datetime": s.datetime,
            "type": s.swing_type,
            "price": round(float(s.price) / (1.0 if adjusted else adjustments.factor_at(adjs, str(s.datetime))), 4),
            "classification": s.classification,
        }
        for s in sw.itertuples(index=False)
    ]

    overlays, note = _engine_overlays(conn, symbol, timeframe, predictor, cfg) if engine else (None, None)
    meta = conn.execute("SELECT name, sector, category FROM tickers WHERE symbol=?", (symbol,)).fetchone()
    return {
        "symbol": symbol,
        "name": meta["name"],
        "sector": meta["sector"],
        "category": meta["category"],
        "timeframe": timeframe,
        "adjusted": adjusted,
        "adjustments": [{"ex_date": ex, "ratio": round(r, 6)} for ex, r in adjs],
        "bars": len(view),
        "bars_available": len(full),
        "first_date": dates.iloc[0],
        "last_date": dates.iloc[-1],
        "candles": {
            "datetime": dates.tolist(),
            **{k: _series(view[k] / f) for k in ("open", "high", "low", "close")},
            "volume": _series(view["volume"] * f),
        },
        "overlays": {
            **{k: price(v) for k, v in avg.items()},
            "bb_upper": price(bb["bb_upper"]),
            "bb_middle": price(bb["bb_middle"]),
            "bb_lower": price(bb["bb_lower"]),
        },
        "panels": {
            "volume_ma": _series(ind["volume_ma"] * f),
            "rsi": _series(ind["rsi"]),
            "macd": _series(ind["macd"]),
            "macd_signal": _series(ind["macd_signal"]),
            "macd_hist": _series(ind["macd_hist"]),
        },
        "params": {
            "sma": smas,
            "ema": emas,
            "bollinger": {"period": bb_period, "std": bb_std},
            "rsi": cfg["rsi"],
            "macd": cfg["macd"],
            "volume_ma": cfg["volume"]["ma_period"],
            "pivot_window": cfg["structure"]["pivot_window"],
        },
        "swings": swings,
        "signals": _signal_history(conn, symbol, dates),
        "engine": overlays,
        "engine_note": note,
    }
