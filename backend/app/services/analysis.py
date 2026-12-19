"""Use-case layer: load bars, run the engine, persist, shape the API response."""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Callable

import numpy as np
import pandas as pd

from dse_core.config import ANALYSIS_BARS, MIN_BARS, TIMEFRAMES, get_config
from dse_core.db import repository as repo
from dse_core.engine import analyze_symbol
from dse_core.memory import HEAVY_JOB_LOCK, release_memory
from dse_core.portfolio import plan as plan_portfolio
from dse_core.resample import resample_ohlcv

from . import adjustments
from .persist import persist_signal, persist_timeframe


class UnknownSymbol(LookupError):
    pass


def _clean(x):
    if isinstance(x, (np.floating, float)):
        return None if np.isnan(x) else round(float(x), 4)
    if isinstance(x, (np.integer,)):
        return int(x)
    if isinstance(x, (np.bool_,)):
        return bool(x)
    if x is pd.NA:
        return None
    return x


def _series(s: pd.Series) -> list:
    return [_clean(v) for v in s.tolist()]


def ensure_derived(conn: sqlite3.Connection, symbol: str) -> None:
    """Store Weekly/Monthly bars derived from Daily, unless a real source already supplied that timeframe.
    Only the periods from the last stored derived bar onwards are rewritten (the latest week/month may still be open)."""
    d = repo.fetch_ohlcv(conn, symbol, "D")
    if len(d) == 0:
        return
    for tf in ("W", "M"):
        existing = conn.execute("SELECT COUNT(*) FROM ohlcv WHERE symbol=? AND timeframe=? AND source!='derived'", (symbol, tf)).fetchone()[
            0
        ]
        if existing:
            continue
        last = conn.execute("SELECT MAX(datetime) FROM ohlcv WHERE symbol=? AND timeframe=? AND source='derived'", (symbol, tf)).fetchone()[
            0
        ]
        r = resample_ohlcv(d, tf)
        if last:
            r = r[r["datetime"] >= last]
        conn.executemany(
            """INSERT INTO ohlcv (symbol, timeframe, datetime, open, high, low, close, volume, source) VALUES (?,?,?,?,?,?,?,?,'derived')
               ON CONFLICT(symbol, timeframe, datetime) DO UPDATE SET open=excluded.open, high=excluded.high, low=excluded.low,
                 close=excluded.close, volume=excluded.volume, fetched_at=datetime('now')""",
            [(symbol, tf, x.datetime, float(x.open), float(x.high), float(x.low), float(x.close), float(x.volume)) for x in r.itertuples()],
        )
    conn.commit()


def fetch_bars(conn: sqlite3.Connection, symbol: str, tf: str, daily: pd.DataFrame | None = None) -> pd.DataFrame:
    """Bars for one timeframe without writing anything: Weekly/Monthly bars a real source supplied, else the same bars
    ensure_derived would store, built in memory from Daily (a few ms). Keeps every GET request read-only."""
    if tf not in ("W", "M"):
        return repo.fetch_ohlcv(conn, symbol, tf)
    sourced = conn.execute("SELECT 1 FROM ohlcv WHERE symbol=? AND timeframe=? AND source!='derived' LIMIT 1", (symbol, tf)).fetchone()
    if sourced:
        return repo.fetch_ohlcv(conn, symbol, tf)
    d = repo.fetch_ohlcv(conn, symbol, "D") if daily is None else daily
    if d.empty:
        return d
    out = resample_ohlcv(d, tf)
    out["source"] = "derived"
    return out


def load_frames(conn: sqlite3.Connection, symbol: str) -> dict[str, pd.DataFrame]:
    """Every timeframe's bars for the engine, read-only (Weekly/Monthly derived in memory when no source has them)."""
    daily = repo.fetch_ohlcv(conn, symbol, "D")
    frames = {}
    for tf in TIMEFRAMES:
        df = daily if tf == "D" else fetch_bars(conn, symbol, tf, daily)
        if ANALYSIS_BARS.get(tf):
            df = df.tail(ANALYSIS_BARS[tf]).reset_index(drop=True)
        if len(df) >= MIN_BARS[tf]:
            frames[tf] = df
    return frames


def run_analysis(
    conn: sqlite3.Connection,
    symbol: str,
    predictor: Callable[[dict], dict | None] | None = None,
    capital: float = 1_000_000.0,
    cfg: dict | None = None,
    persist: bool = True,
) -> dict:
    """One engine run. Request handlers pass persist=False and stay read-only, so they never wait on SQLite's single
    writer; the computed tables are written by the background signal scan after each data update."""
    cfg = cfg or get_config()
    if conn.execute("SELECT 1 FROM tickers WHERE symbol=?", (symbol,)).fetchone() is None:
        raise UnknownSymbol(symbol)
    if persist:
        ensure_derived(conn, symbol)  # the indicator tables reference the Weekly/Monthly rows they were computed on
    frames = load_frames(conn, symbol)
    result = analyze_symbol(frames, cfg, capital, predictor)  # ValueError if too little daily data
    if persist:
        for tf, res in result["results"].items():
            persist_timeframe(conn, symbol, tf, res, result["per_timeframe"][tf], cfg["weights_version"], cfg)
        persist_signal(conn, symbol, result)
        conn.commit()
    return result


def to_response(symbol: str, result: dict, chart_tf: str, limit: int, unadjust: list[tuple[str, float]] | None = None) -> dict:
    """JSON-safe shape returned by GET /analysis/{symbol}. With `unadjust` (the symbol's price_adjustments), the chart's
    candles, EMAs and swing points are shown at the prices actually traded; indicators and signals stay on adjusted data."""
    per_tf = {}
    for tf, res in result["results"].items():
        sc = result["per_timeframe"][tf]
        per_tf[tf] = {
            "bias": res["bias"],
            "alignment": result["alignment"][tf],
            "action": sc["action"],
            "score": sc["final_score"],
            "confidence": sc["confidence"],
            "components": sc["components"],
            "risk_penalty": sc["risk_penalty"],
            "risk_flags": sc["risk_flags"],
            "structure": {k: _clean(v) for k, v in res["state"].items()},
            "fibonacci": {
                "anchor": res["anchor"],
                "zone": res["zone"],
                "levels": [{**lv, "price": round(float(lv["price"]), 2)} for lv in res["fib"]],
            },
            "models": [m.to_dict() for m in res["models"]],
        }
    chart = None
    if chart_tf in result["results"]:
        res = result["results"][chart_tf]
        df, ind = res["df"].tail(limit), res["ind"].tail(limit)
        sw = res["swings"]
        sw = sw[sw["idx"] >= len(res["df"]) - limit]
        f = adjustments.factors(df["datetime"], unadjust) if unadjust else np.ones(len(df))
        prices = {k: df[k] / f for k in ("open", "high", "low", "close")}
        chart = {
            "timeframe": chart_tf,
            "adjusted": not unadjust,
            "adjustments": [{"ex_date": ex, "ratio": round(r, 6)} for ex, r in unadjust or []],
            "candles": {
                "datetime": df["datetime"].astype(str).tolist(),
                **{k: _series(v) for k, v in prices.items()},
                "volume": _series(df["volume"] * f),
            },
            "indicators": {
                **{k: _series(ind[k]) for k in ("rsi", "macd", "macd_signal", "macd_hist", "mfi", "rel_volume")},
                **{k: _series(ind[k] / f) for k in ("ema20", "ema50")},
            },
            "swings": [
                {
                    "datetime": s.datetime,
                    "type": s.swing_type,
                    "price": round(float(s.price) / adjustments.factor_at(unadjust or [], str(s.datetime)), 2),
                    "classification": s.classification,
                }
                for s in sw.itertuples(index=False)
            ],
        }
    return {
        "symbol": symbol,
        "as_of": result["as_of"],
        "weights_version": result["weights_version"],
        "signal": {
            "action": result["action"],
            "score": result["score"],
            "confidence": result["confidence"],
            "confidence_rule": result["confidence_rule"],
            "why": result["why"],
            "alignment": result["alignment"],
        },
        "plan": result["plan"],
        "ai": result["ai"],
        "per_timeframe": per_tf,
        "chart": chart,
    }


def compact_signal(conn: sqlite3.Connection, symbol: str, result: dict) -> dict:
    p = result["plan"]
    return {
        "symbol": symbol,
        "sector": repo.get_sector(conn, symbol),
        "as_of": result["as_of"],
        "action": result["action"],
        "score": result["score"],
        "confidence": result["confidence"],
        "risk_score": p["risk_score"],
        "entry": p["entry"],
        "stop_loss": p["stop_loss"],
        "targets": p["targets"],
        "alignment": result["alignment"],
        "ai_trusted": bool(result["ai"] and result["ai"].get("trusted_success")),
    }


_CACHE: dict[tuple, tuple] = {}
_CACHE_LOCK = threading.Lock()


def clear_signal_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


def _data_key(conn: sqlite3.Connection, symbol: str) -> tuple:
    return tuple(
        conn.execute(
            "SELECT MAX(datetime), COUNT(*), ROUND(SUM(close), 2) FROM ohlcv WHERE symbol=? AND timeframe='D'", (symbol,)
        ).fetchone()
    )


def scan(
    conn: sqlite3.Connection, symbols: list[str] | None, predictor, capital: float, cfg: dict, persist: bool = False
) -> tuple[list[dict], list[dict]]:
    """Analyse many symbols (default: every active, tradable share). Returns (signals, skipped) so one bad ticker never
    breaks the scan. Results are cached per symbol until its daily data changes, so after the first full-market scan
    (or the scheduler's warm-up) the scanner answers immediately."""
    names = symbols or [t["symbol"] for t in repo.list_tickers(conn, tradable_only=True)]
    if len(names) > 20:
        with HEAVY_JOB_LOCK:  # wait while a model training run is using the memory
            try:
                return _scan(conn, names, predictor, capital, cfg, persist)
            finally:
                release_memory()  # a full-market scan churns through ~400 shares' frames
    return _scan(conn, names, predictor, capital, cfg, persist)


def _scan(
    conn: sqlite3.Connection, names: list[str], predictor, capital: float, cfg: dict, persist: bool = False
) -> tuple[list[dict], list[dict]]:
    cfg_key = json.dumps(cfg, sort_keys=True, default=str)
    signals, skipped = [], []
    for sym in names:
        key = (sym, round(float(capital), 2), cfg_key)
        try:
            dk = _data_key(conn, sym)
            with _CACHE_LOCK:
                hit = _CACHE.get(key)
            if hit and hit[0] == dk:
                signals.append(hit[1])
                continue
            sig = compact_signal(conn, sym, run_analysis(conn, sym, predictor, capital, cfg, persist))
            with _CACHE_LOCK:
                _CACHE[key] = (dk, sig)
            signals.append(sig)
        except UnknownSymbol:
            skipped.append({"symbol": sym, "reason": "unknown symbol"})
        except ValueError as exc:
            skipped.append({"symbol": sym, "reason": str(exc)})
    return signals, skipped


def portfolio_plan(conn: sqlite3.Connection, req: dict, predictor, cfg: dict) -> dict:
    cfg = get_config({"portfolio": {k: req[k] for k in ("max_holdings", "max_position_pct", "allocation_mode") if req.get(k) is not None}})
    signals, skipped = scan(conn, req.get("symbols"), predictor, req["capital"], cfg)
    result = plan_portfolio(signals, req["capital"], cfg)
    result["skipped"] = skipped
    result["signals_evaluated"] = len(signals)
    if req.get("save"):
        save_plan(conn, req.get("portfolio_name", "default"), result)
    return result


def save_plan(conn: sqlite3.Connection, name: str, plan: dict) -> None:
    conn.execute("DELETE FROM portfolio WHERE portfolio_name=? AND status='candidate'", (name,))
    for a in plan["allocations"]:
        conn.execute(
            "INSERT INTO portfolio (portfolio_name, symbol, status, rank, target_weight, quantity) VALUES (?,?,?,?,?,?)",
            (name, a["symbol"], "candidate", a["rank"], a["weight_pct"] / 100, a["quantity"]),
        )
    repo.log_audit(conn, "portfolio_saved", name, {"positions": len(plan["allocations"])}, actor="user", commit=False)
    conn.commit()


def saved_portfolio(conn: sqlite3.Connection, name: str) -> list[dict]:
    rows = conn.execute(
        "SELECT symbol, status, rank, target_weight, quantity, avg_cost FROM portfolio WHERE portfolio_name=? ORDER BY rank", (name,)
    ).fetchall()
    return [dict(r) for r in rows]
