"""What the API, the scheduler and other modules (such as the AI fund manager) call.

  train(conn)          walk-forward backtest of the last ~2 years, fit of the newest model, promotion decision
  daily(conn)          evaluate every list whose next session has arrived, then make the list for the latest session
  top10(conn)          a stored list with reasons and (once known) outcomes
  performance(conn)    live track record: prediction rate and returns of the stored lists vs the market
  top10_for_agent()    compact read-only view for tool-using agents

A list is made from the prices of session `as_of` (after the close) and is judged on the NEXT session's close."""

from __future__ import annotations

import logging
import sqlite3
import threading
import time

import numpy as np
import pandas as pd

from . import backtest as bt
from . import config, store
from . import features as F
from .model import RankModel

log = logging.getLogger("backend.ranking")
DISCLAIMER = (
    "Statistical ranking for research and decision support, not investment advice. Next-session moves are mostly noise; "
    "a ranking that beat the market in the past can fail in the future, and correlation is not causation."
)

_lock = threading.Lock()
_state: dict = {"running": False, "job": None, "message": "idle", "started": None}


class NoModel(LookupError):
    pass


def state() -> dict:
    return dict(_state)


def _run(job: str, fn, *args, **kwargs) -> dict:
    """One ranking job at a time (training can take several minutes)."""
    if not _lock.acquire(blocking=False):
        return {"status": "busy", "message": f"{_state['job']} is already running"}
    _state.update(running=True, job=job, message="starting", started=store.now())
    try:
        return fn(*args, **kwargs)
    finally:
        _state.update(running=False, job=None, message="idle", started=None)
        _lock.release()


def _progress(msg: str) -> None:
    _state["message"] = msg
    log.info("ranking: %s", msg)


def dsex_returns(conn: sqlite3.Connection, days: list[str]) -> pd.Series:
    """Next-session DSEX return keyed by day, for the sessions the stored index covers (dse_data.csv plus the daily update)."""
    rows = conn.execute(
        "SELECT substr(datetime,1,10), close FROM ohlcv WHERE symbol='00DSEX' AND timeframe='D' ORDER BY datetime"
    ).fetchall()
    if not rows:
        return pd.Series(dtype=float)
    s = pd.Series({d: c for d, c in rows}).reindex(days)
    return (s.shift(-1) / s - 1).dropna()


# --------------------------------------------------------------------------------------------- training
def train(
    conn: sqlite3.Connection,
    sessions: int | None = None,
    train_sessions: int | None = None,
    every: int | None = None,
    fast: bool = False,
    actor: str = "scheduler",
) -> dict:
    return _run("train", _train, conn, sessions, train_sessions, every, fast, actor)


def _train(conn, sessions, train_sessions, every, fast, actor) -> dict:
    started = store.now()
    store.job(conn, "train", "running", "building features", started=started)
    t0 = time.perf_counter()
    try:
        sessions = sessions or config.RANK_BACKTEST_SESSIONS
        train_sessions = train_sessions or config.RANK_TRAIN_SESSIONS
        days = F.market_days(conn)
        need = sessions + train_sessions + config.PURGE_SESSIONS + 2
        if len(days) < train_sessions + 60:
            raise ValueError(f"only {len(days)} trading sessions stored; the ranking model needs at least {train_sessions + 60}")
        first = days[max(0, len(days) - need)]
        _progress(f"building features from {first}")
        panel = F.add_targets(F.build_panel(conn, first))
        _progress("walk-forward backtest")
        result = bt.run(panel, sessions, train_sessions, every, fast=fast, progress=_progress, dsex=dsex_returns(conn, days))
        bid = store.save_backtest(conn, result)
        _progress("fitting the newest model")
        model, used = bt.latest_fit(panel, train_sessions, fast=fast)
        current = store.production(conn)
        cur_daily = store.backtest_daily(conn, current["backtest_id"]) if current and current.get("backtest_id") else None
        ok, why = bt.promote(result["summary"], current["metrics"] if current else None, result["daily"], cur_daily)
        version = "rank-" + store.now().replace("-", "").replace(":", "").replace(" ", "-")
        store.save_model(
            conn,
            version,
            "production" if ok else "rejected",
            model.dumps(),
            model.describe(),
            result["summary"],
            why,
            bid,
            used[0],
            used[-1],
            int(panel["date"].isin(set(used)).sum()),
        )
        details = {
            "version": version,
            "promoted": ok,
            "decision": why,
            "backtest_id": bid,
            "seconds": round(time.perf_counter() - t0),
            "summary": {
                k: result["summary"].get(k)
                for k in (
                    "days",
                    "mean_excess",
                    "mean_net_excess",
                    "hit_rate_beat_market",
                    "rank_ic_mean",
                    "p_value_vs_random",
                    "significant",
                )
            },
        }
        store.job(conn, "train", "ok", f"{version}: {why}", details, started=started)
        return {"status": "ok"} | details
    except Exception as exc:
        log.exception("ranking training failed")
        store.job(conn, "train", "failed", str(exc)[:500], started=started)
        return {"status": "failed", "message": str(exc)}


def load_model(conn: sqlite3.Connection) -> tuple[dict, RankModel]:
    row = store.production(conn, with_artifact=True)
    if not row:
        raise NoModel("no ranking model yet: run POST /api/v1/ranking/train (takes several minutes)")
    return row, RankModel.loads(row.pop("artifact"))


def needs_training(conn: sqlite3.Connection) -> bool:
    prod = store.production(conn)
    if not prod:
        return True
    age = pd.Timestamp(store.now()) - pd.Timestamp(prod["created_at"])
    return age.days >= config.RANK_RETRAIN_DAYS


# --------------------------------------------------------------------------------------------- daily list
def generate(conn: sqlite3.Connection) -> dict:
    """Make and store the Top N for the latest complete session (no-op when that list already exists)."""
    days = F.market_days(conn)
    if not days:
        return {"status": "skipped", "message": "no market data"}
    as_of = days[-1]
    if store.has_list(conn, as_of):
        return {"status": "exists", "as_of": as_of}
    row, model = load_model(conn)
    panel = F.build_panel(conn, as_of)
    day = panel[(panel["date"] == as_of) & (panel["is_active"].fillna(1) == 1)].reset_index(drop=True)
    picks = model.rank_day(day, config.RANK_TOP_N)
    if picks.empty:
        return {"status": "skipped", "as_of": as_of, "message": "no eligible shares"}
    reasons = model.reasons(day, picks)
    n = store.save_list(conn, as_of, row["version"], picks, reasons)
    return {"status": "ok", "as_of": as_of, "picks": n, "model_version": row["version"]}


def evaluate(conn: sqlite3.Connection) -> dict:
    """Score every stored list whose next session is now in the database. Returns are computed from the current
    (consistently back-adjusted) prices, so a bonus issue in between does not look like a loss."""
    todo = store.pending(conn)
    if not todo:
        return {"status": "ok", "evaluated": 0}
    days = F.market_days(conn, since=todo[0])
    ready = [d for d in todo if F.next_session(days, d)]
    if not ready:
        return {"status": "ok", "evaluated": 0, "waiting": todo}
    panel = F.add_targets(F.build_panel(conn, ready[0]))
    rows = []
    for as_of in ready:
        nxt = F.next_session(days, as_of)
        day = panel[panel["date"] == as_of]
        mkt = day.loc[day["in_train"], "fwd_ret"].mean()
        lst = store.lists(conn, as_of=as_of)
        bars = day.set_index("symbol")
        for r in lst.itertuples(index=False):
            if r.eval_date is not None and not pd.isna(r.eval_date):
                continue
            if r.symbol in bars.index and not pd.isna(bars.at[r.symbol, "fwd_ret"]):
                ret = float(bars.at[r.symbol, "fwd_ret"])
                traded = int(bars.at[r.symbol, "next_traded"] == 1)
                next_close = float(r.close) * (1 + ret)
            else:  # delisted or a data gap: no next price, counted as unchanged
                ret, traded, next_close = 0.0, 0, float(r.close)
            m = None if pd.isna(mkt) else float(mkt)
            rows.append(
                (
                    as_of,
                    r.symbol,
                    nxt,
                    next_close,
                    ret,
                    m,
                    None if m is None else ret - m,
                    None if m is None else int(ret > m),
                    int(ret > 0),
                    traded,
                )
            )
    store.save_outcomes(conn, rows)
    return {"status": "ok", "evaluated": len(rows), "lists": ready}


def daily(conn: sqlite3.Connection, actor: str = "scheduler") -> dict:
    return _run("daily", _daily, conn, actor)


def _daily(conn, actor) -> dict:
    started = store.now()
    store.job(conn, "daily", "running", "evaluating and ranking", started=started)
    try:
        ev = evaluate(conn)
        try:
            gen = generate(conn)
        except NoModel as exc:
            gen = {"status": "no_model", "message": str(exc)}
        details = {"evaluate": ev, "generate": gen}
        store.job(
            conn,
            "daily",
            "ok",
            f"evaluated {ev.get('evaluated', 0)} picks; list: {gen.get('status')} {gen.get('as_of', '')}".strip(),
            details,
            started=started,
        )
        return {"status": "ok"} | details
    except Exception as exc:
        log.exception("ranking daily job failed")
        store.job(conn, "daily", "failed", str(exc)[:500], started=started)
        return {"status": "failed", "message": str(exc)}


# --------------------------------------------------------------------------------------------- reading
def _clean(v):
    if v is None:
        return None
    if isinstance(v, (float, np.floating)):
        return None if np.isnan(v) else round(float(v), 6)
    if isinstance(v, (np.integer,)):
        return int(v)
    return v


def _records(df: pd.DataFrame) -> list[dict]:
    import json

    out = []
    for r in df.to_dict("records"):
        r = {k: _clean(v) for k, v in r.items()}
        r["reasons"] = json.loads(r.pop("reasons_json") or "[]")
        r["high_confidence"] = bool(r.get("high_confidence"))
        out.append(r)
    return out


def top10(conn: sqlite3.Connection, as_of: str | None = None) -> dict:
    as_of = as_of or store.latest_as_of(conn)
    if not as_of:
        raise NoModel("no Top 10 list stored yet")
    df = store.lists(conn, as_of=as_of)
    if df.empty:
        raise LookupError(f"no list for {as_of}")
    days = F.market_days(conn, since=as_of)
    evaluated = df["eval_date"].notna().all()
    picks = _records(df)
    summary = None
    if evaluated:
        summary = {
            "eval_date": picks[0]["eval_date"],
            "hit_rate": float(df["beat"].mean()),
            "up_rate": float(df["up"].mean()),
            "mean_ret": float(df["ret"].mean()),
            "market_ret": _clean(df["market_ret"].iloc[0]),
            "excess": _clean(float(df["ret"].mean() - df["market_ret"].iloc[0])) if df["market_ret"].notna().any() else None,
        }
    model = store.production(conn)
    return {
        "as_of": as_of,
        "for_session": F.next_session(days, as_of) or "next session",
        "model_version": picks[0]["model_version"],
        "evaluated": bool(evaluated),
        "result": summary,
        "picks": picks,
        "model_edge_proven": bool(model and model["metrics"] and model["metrics"].get("significant")),
        "disclaimer": DISCLAIMER,
    }


def previous(conn: sqlite3.Connection) -> dict | None:
    """The most recent list that has been evaluated."""
    row = conn.execute(
        "SELECT MAX(p.as_of) FROM top10_predictions p JOIN top10_outcomes o ON o.as_of=p.as_of AND o.symbol=p.symbol"
    ).fetchone()
    return top10(conn, row[0]) if row and row[0] else None


def performance(conn: sqlite3.Connection, days: int = 250, window: int = 20) -> dict:
    """Live track record of the stored lists: prediction rate (share of picks that beat the market average next
    session), rise rate and returns, overall and as a rolling `window`-list average."""
    df = store.lists(conn)
    df = df[df["eval_date"].notna()]
    if df.empty:
        return {"lists": 0, "daily": [], "disclaimer": DISCLAIMER}
    g = df.groupby("as_of")
    d = pd.DataFrame(
        {
            "hit_rate": g["beat"].mean(),
            "up_rate": g["up"].mean(),
            "mean_ret": g["ret"].mean(),
            "market_ret": g["market_ret"].first(),
            "model_version": g["model_version"].first(),
        }
    ).sort_index()
    d["excess"] = d["mean_ret"] - d["market_ret"]
    d["rolling_hit_rate"] = d["hit_rate"].rolling(window, min_periods=1).mean()
    d["cum_ret"] = (1 + d["mean_ret"].fillna(0)).cumprod() - 1
    d["cum_market"] = (1 + d["market_ret"].fillna(0)).cumprod() - 1
    d = d.tail(days)
    prod = store.production(conn)
    expected = prod["metrics"] if prod and prod.get("metrics") else {}
    return {
        "lists": int(len(d)),
        "picks": int(df["as_of"].isin(d.index).sum()),
        "hit_rate": _clean(df["beat"].mean()),
        "up_rate": _clean(df["up"].mean()),
        "mean_ret": _clean(d["mean_ret"].mean()),
        "mean_market_ret": _clean(d["market_ret"].mean()),
        "mean_excess": _clean(d["excess"].mean()),
        "days_beating_market": _clean((d["excess"] > 0).mean()),
        "rolling_window": window,
        "backtest_hit_rate": expected.get("hit_rate_beat_market"),
        "backtest_base_rate": expected.get("base_rate_beat_market"),
        "daily": [{"as_of": i} | {k: _clean(v) for k, v in r.items()} for i, r in d.iterrows()],
        "disclaimer": DISCLAIMER,
    }


def backtest_view(conn: sqlite3.Connection, backtest_id: int | None = None) -> dict:
    if backtest_id is None:
        prod = store.production(conn)
        backtest_id = prod["backtest_id"] if prod else None
    b = store.backtest(conn, backtest_id)
    if not b:
        raise NoModel("no backtest yet: run POST /api/v1/ranking/train")
    daily_df = store.backtest_daily(conn, b["id"])
    rows = [{k: _clean(v) for k, v in r.items()} for r in daily_df.drop(columns=["backtest_id"]).to_dict("records")]
    return b | {"daily": rows, "disclaimer": DISCLAIMER}


def status(conn: sqlite3.Connection) -> dict:
    prod = store.production(conn)
    last_session = conn.execute("SELECT MAX(as_of) FROM top10_predictions").fetchone()[0]
    return {
        "running": state(),
        "jobs": store.jobs(conn),
        "production_model": {k: prod[k] for k in ("version", "created_at", "train_from", "train_to", "decision", "backtest_id")}
        | {"description": prod["description"]}
        if prod
        else None,
        "latest_list": last_session,
        "pending_evaluation": store.pending(conn),
        "settings": {
            "retrain_every_days": config.RANK_RETRAIN_DAYS,
            "backtest_sessions": config.RANK_BACKTEST_SESSIONS,
            "train_sessions": config.RANK_TRAIN_SESSIONS,
            "walk_forward_retrain_every": config.RANK_RETRAIN_EVERY,
            "cost_per_side_pct": config.RANK_COST_PER_SIDE_PCT,
            "excluded_categories": config.RANK_EXCLUDE_CATEGORIES,
            "min_price": config.RANK_MIN_PRICE,
            "limit_up_pct": config.RANK_LIMIT_UP_PCT,
            "top_n": config.RANK_TOP_N,
        },
    }


def top10_for_agent(conn: sqlite3.Connection) -> dict:
    """Compact, read-only view of the latest list for tool-using agents (no reasons beyond the top three)."""
    try:
        t = top10(conn)
    except LookupError as exc:
        return {"available": False, "message": str(exc)}
    prod = store.production(conn)
    m = prod["metrics"] if prod and prod.get("metrics") else {}
    return {
        "available": True,
        "as_of": t["as_of"],
        "for_session": t["for_session"],
        "model_version": t["model_version"],
        "edge_proven_in_backtest": t["model_edge_proven"],
        "backtest": {
            k: m.get(k)
            for k in ("days", "hit_rate_beat_market", "base_rate_beat_market", "mean_excess", "mean_net_excess", "p_value_vs_random")
        },
        "picks": [
            {
                "rank": p["rank"],
                "symbol": p["symbol"],
                "sector": p["sector"],
                "p_beat_market": p["p_beat"],
                "p_up": p["p_up"],
                "high_confidence": p["high_confidence"],
                "reasons": [r["label"] for r in p["reasons"] if r["effect"] > 0][:3],
            }
            for p in t["picks"]
        ],
        "disclaimer": DISCLAIMER,
    }
