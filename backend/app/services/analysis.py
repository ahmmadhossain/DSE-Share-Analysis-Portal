"""Use-case layer: load bars, run the engine, persist, shape the API response."""

from __future__ import annotations

import hashlib
import json
import logging
import os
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

from . import adjustments, data_summary
from .persist import persist_signal, persist_timeframe
from .result_cache import ResultCache

log = logging.getLogger("backend.analysis")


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


def ensure_derived(conn: sqlite3.Connection, symbol: str, commit: bool = True) -> None:
    """Store Weekly/Monthly bars derived from Daily, unless a real source already supplied that timeframe.

    Normally only the periods from the last stored derived bar onwards are rewritten (the latest week/month may still be
    open). If the stored bars before that do not match the Daily history (bars missing, or left over from an older
    history), the whole timeframe is rebuilt, so every bar the engine analyses exists for the results to reference.
    commit=False leaves the rows in the caller's transaction."""
    d = repo.fetch_ohlcv(conn, symbol, "D")
    if len(d) == 0:
        return
    for tf in ("W", "M"):
        sourced = conn.execute("SELECT 1 FROM ohlcv WHERE symbol=? AND timeframe=? AND source!='derived' LIMIT 1", (symbol, tf)).fetchone()
        if sourced:
            continue
        r = resample_ohlcv(d, tf)
        want = set(r["datetime"].astype(str))
        stored = {
            row[0] for row in conn.execute("SELECT datetime FROM ohlcv WHERE symbol=? AND timeframe=? AND source='derived'", (symbol, tf))
        }
        last = max(stored) if stored else None
        stale = stored - want
        complete = not stale and {x for x in want if last and x < last} <= stored
        if stale:  # bars of an older history; their computed rows go with them (ON DELETE CASCADE)
            conn.executemany(
                "DELETE FROM ohlcv WHERE symbol=? AND timeframe=? AND datetime=? AND source='derived'", [(symbol, tf, x) for x in stale]
            )
        if last and complete:
            r = r[r["datetime"].astype(str) >= last]
        elif last:
            log.warning("rebuilding %s %s bars of %s: %s stored, %s expected", tf, "derived", symbol, len(stored), len(want))
        conn.executemany(
            """INSERT INTO ohlcv (symbol, timeframe, datetime, open, high, low, close, volume, source) VALUES (?,?,?,?,?,?,?,?,'derived')
               ON CONFLICT(symbol, timeframe, datetime) DO UPDATE SET open=excluded.open, high=excluded.high, low=excluded.low,
                 close=excluded.close, volume=excluded.volume, fetched_at=datetime('now')""",
            [(symbol, tf, x.datetime, float(x.open), float(x.high), float(x.low), float(x.close), float(x.volume)) for x in r.itertuples()],
        )
    if commit:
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
    if not persist:
        return analyze_symbol(load_frames(conn, symbol), cfg, capital, predictor)  # ValueError if too little daily data
    # The analysis runs first, without the write lock (it reads the bars and may ask the model service). Then the
    # Weekly/Monthly bars the results reference are stored and the results written in ONE short write transaction, so
    # no other writer (the DSE update, a price adjustment, the index update) can delete those bars in between. If the
    # Daily history changed meanwhile and a referenced bar no longer exists, the write fails and the scan retries.
    result = analyze_symbol(load_frames(conn, symbol), cfg, capital, predictor)  # ValueError if too little daily data
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        ensure_derived(conn, symbol, commit=False)
        for tf, res in result["results"].items():
            persist_timeframe(conn, symbol, tf, res, result["per_timeframe"][tf], cfg["weights_version"], cfg)
        persist_signal(conn, symbol, result)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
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


_CACHE: dict[tuple, dict] = {}  # (symbol, data_key, cfg_key, model_key) -> compact signal
_CACHE_LOCK = threading.Lock()
_SCANS = ResultCache(8)  # whole-market scans: (data_key, cfg_key, model_key) -> (signals, skipped)
SCAN_WAIT_S = float(os.getenv("SCAN_WAIT_S", "20"))  # a visitor waits this long for a full-market scan, then gets 503
RESPONSES = ResultCache(int(os.getenv("ANALYSIS_CACHE_ENTRIES", "1024")))  # shaped API answers (analysis, chart)


CLEAR_HOOKS: list = []  # other caches of computed answers (app.http_cache) register their clear() here


def clear_signal_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()
    _SCANS.clear()
    RESPONSES.clear()
    for hook in CLEAR_HOOKS:
        hook()


def data_key(conn: sqlite3.Connection) -> tuple:
    """What every computed answer depends on, in three tiny queries: the last price write (every import, sync and DSE
    update records an ingest run), the corporate-action adjustments and the ticker metadata. Unlike a per-share
    checksum it costs the same for one share or the whole market, and it changes in every worker process at once."""
    run = conn.execute("SELECT id, status, finished_at, rows_written FROM ingest_runs ORDER BY id DESC LIMIT 1").fetchone()
    adj = conn.execute("SELECT COUNT(*), MAX(detected_at) FROM price_adjustments").fetchone()
    tick = conn.execute("SELECT COUNT(*), SUM(is_active), MAX(updated_at) FROM tickers").fetchone()
    return (tuple(run) if run else None, tuple(adj), tuple(tick))


def cfg_key(cfg: dict) -> str:
    """The engine settings a signal depends on. The portfolio block (holdings, position cap, allocation) and the capital
    only size positions, so they are left out: one scan serves every portfolio plan, whatever amount is typed in."""
    return json.dumps({k: v for k, v in cfg.items() if k != "portfolio"}, sort_keys=True, default=str)


def model_key(predictor) -> object:
    """Version of the AI model behind `predictor` (a ModelClient.predict), so a retrained model gets fresh signals."""
    version = getattr(getattr(predictor, "__self__", None), "version", None)
    try:
        return version() if callable(version) else None
    except Exception:
        return None


def _copy(scan_result: tuple[list[dict], list[dict]]) -> tuple[list[dict], list[dict]]:
    """Callers sort, filter and annotate the lists they get, so hand out copies of the cached ones."""
    sigs, skipped = scan_result
    return [dict(s) for s in sigs], [dict(s) for s in skipped]


def scan(
    conn: sqlite3.Connection, symbols: list[str] | None, predictor, capital: float, cfg: dict, persist: bool = False
) -> tuple[list[dict], list[dict]]:
    """Analyse many symbols (default: every active, tradable share). Returns (signals, skipped) so one bad ticker never
    breaks the scan.

    The full-market scan (signals page, portfolio plan) is computed once per data version: by the background job after
    each DSE update (persist=True, which also stores it in SQLite for the other worker processes), or else by the first
    request, while concurrent requests wait for that one result. Per-share results are cached too, so a plan for a
    hand-picked list of shares reuses them."""
    key = (data_key(conn), cfg_key(cfg), model_key(predictor))
    if symbols is None and not persist:
        hit = _SCANS.get(key)
        if hit is not None:
            return _copy(hit)
        return _copy(
            _SCANS.get_or_compute(
                key,
                lambda: _stored_scan(conn, key) or _heavy_scan(conn, _all_symbols(conn), predictor, capital, cfg, key),
                wait_timeout=SCAN_WAIT_S,
            )
        )
    names = symbols or _all_symbols(conn)
    result = (
        _heavy_scan(conn, names, predictor, capital, cfg, key, persist)
        if len(names) > 20
        else _scan(conn, names, predictor, capital, cfg, key, persist)
    )
    if symbols is None:
        _SCANS.put(key, result)
        if persist:
            _store_scan(conn, key, result)
    return _copy(result)


def _all_symbols(conn: sqlite3.Connection) -> list[str]:
    return [t["symbol"] for t in data_summary.list_tickers(conn, tradable_only=True)]  # cached, same order as repo


def _heavy_scan(conn, names, predictor, capital, cfg, key, persist=False):
    with HEAVY_JOB_LOCK:  # wait while a model training run is using the memory
        try:
            return _scan(conn, names, predictor, capital, cfg, key, persist)
        finally:
            release_memory()  # a full-market scan churns through ~400 shares' frames


def _scan_id(key: tuple) -> str:
    return hashlib.sha256(json.dumps(key, default=str).encode()).hexdigest()


def _stored_scan(conn: sqlite3.Connection, key: tuple) -> tuple[list[dict], list[dict]] | None:
    """The full-market scan the background job stored for this data version, if any (shared by all worker processes)."""
    row = conn.execute("SELECT signals_json, skipped_json FROM signal_scans WHERE scan_id=?", (_scan_id(key),)).fetchone()
    return (json.loads(row[0]), json.loads(row[1])) if row else None


def has_stored_scan(conn: sqlite3.Connection, predictor, cfg: dict) -> bool:
    """Whether the full-market scan for the current data version is already stored (start-up skips the warm-up then)."""
    return _stored_scan(conn, (data_key(conn), cfg_key(cfg), model_key(predictor))) is not None


def _store_scan(conn: sqlite3.Connection, key: tuple, result: tuple[list[dict], list[dict]]) -> None:
    conn.execute("DELETE FROM signal_scans")  # only the newest data version is ever read
    conn.execute(
        "INSERT INTO signal_scans (scan_id, signals_json, skipped_json) VALUES (?, ?, ?)",
        (_scan_id(key), json.dumps(result[0], default=str), json.dumps(result[1], default=str)),
    )
    conn.commit()


def _scan(
    conn: sqlite3.Connection, names: list[str], predictor, capital: float, cfg: dict, key: tuple, persist: bool = False
) -> tuple[list[dict], list[dict]]:
    dk, ck, mk = key
    signals, skipped = [], []
    for sym in names:
        skey = (sym, dk, ck, mk)
        try:
            with _CACHE_LOCK:
                hit = _CACHE.get(skey)
            if hit is not None and not persist:
                signals.append(hit)
                continue
            sig = compact_signal(conn, sym, _analyse(conn, sym, predictor, capital, cfg, persist))
            with _CACHE_LOCK:
                _CACHE[skey] = sig
            signals.append(sig)
        except UnknownSymbol:
            skipped.append({"symbol": sym, "reason": "unknown symbol"})
        except ValueError as exc:
            skipped.append({"symbol": sym, "reason": str(exc)})
    return signals, skipped


def _analyse(conn: sqlite3.Connection, sym: str, predictor, capital: float, cfg: dict, persist: bool) -> dict:
    """run_analysis for the scan. A failure to STORE the results never drops the share from the signal list: the store
    is tried once more, and if it still fails the signal is computed without storing it."""
    if not persist:
        return run_analysis(conn, sym, predictor, capital, cfg, False)
    for attempt in (1, 2):
        try:
            return run_analysis(conn, sym, predictor, capital, cfg, True)
        except sqlite3.IntegrityError as exc:
            log.warning("signal scan: could not store %s (attempt %s): %s", sym, attempt, exc)
    return run_analysis(conn, sym, predictor, capital, cfg, False)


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
