"""Storage of the AI fund manager's runs and picks, and its track record against the prices that followed.

The track record is computed on request from ohlcv (never stored), like the event study: for every recommended share,
the return after 1, 5 and 10 trading days from the close of the recommendation day, the DSEX (or market proxy) return
over the same days, and whether the risk engine's stop-loss or first target was touched first within 10 days. When a
day's range touches both, it counts as a stop (the cautious reading).
"""

from __future__ import annotations

import json
import sqlite3

import numpy as np

from dse_core.db import repository as repo

from .event_study import market_returns

HORIZONS = (1, 5, 10)
OUTCOME_DAYS = 10


def _r(x, nd: int = 2):
    return None if x is None or not np.isfinite(x) else round(float(x), nd)


# ------------------------------------------------------------------------------------------------------ writes
def create_run(
    conn: sqlite3.Connection, trigger: str, model: str, as_of: str | None, data_key: str | None = None, top10_as_of: str | None = None
) -> int:
    cur = conn.execute(
        "INSERT INTO fund_manager_runs (trigger, model, status, as_of, data_key, top10_as_of) VALUES (?,?, 'running', ?,?,?)",
        (trigger, model, as_of, data_key, top10_as_of),
    )
    conn.commit()
    return int(cur.lastrowid)


def finish_run(
    conn: sqlite3.Connection, run_id: int, status: str, usage: dict, trace: list[dict], report: dict | None, error: str | None
) -> None:
    report = report or {}
    conn.execute(
        """UPDATE fund_manager_runs SET finished_at=datetime('now'), status=?, risk_level=?, market_view=?, summary=?, report_json=?,
             steps=?, prompt_tokens=?, completion_tokens=?, cost_usd=?, trace_json=?, error=?, models_used=? WHERE id=?""",
        (
            status,
            report.get("market_risk"),
            report.get("market_view"),
            report.get("summary"),
            json.dumps(report) if report else None,
            usage.get("steps", 0),
            usage.get("prompt_tokens", 0),
            usage.get("completion_tokens", 0),
            round(usage.get("cost_usd", 0.0), 6),
            json.dumps(trace),
            (error or "")[:500] or None,
            ", ".join(f"{m} ({n})" for m, n in (usage.get("models") or {}).items()) or None,  # model (calls)
            run_id,
        ),
    )
    for rank, p in enumerate(report.get("picks") or [], 1):
        conn.execute(
            """INSERT INTO fund_manager_picks (run_id, rank, symbol, as_of, entry_price, stop_loss, target, allocation_pct, conviction,
                 engine_action, engine_score, engine_risk_score, rationale, invalidation, evidence_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                run_id,
                rank,
                p["symbol"],
                p["as_of"],
                p["entry_price"],
                p.get("stop_loss"),
                p.get("target"),
                p.get("allocation_pct"),
                p.get("conviction"),
                p.get("engine_action"),
                p.get("engine_score"),
                p.get("engine_risk_score"),
                p.get("rationale"),
                p.get("invalidation"),
                json.dumps(p.get("evidence") or []),
            ),
        )
    repo.log_audit(
        conn, "fund_manager_run", str(run_id), {"status": status, "picks": len(report.get("picks") or [])}, actor="ai", commit=False
    )
    conn.commit()


def fail_stale_runs(conn: sqlite3.Connection) -> None:
    """A run still 'running' at start-up was cut off by a restart."""
    conn.execute("UPDATE fund_manager_runs SET status='failed', error='interrupted by a restart' WHERE status='running'")
    conn.commit()


# ------------------------------------------------------------------------------------------------------- reads
RUN_COLS = (
    "id, created_at, finished_at, as_of, trigger, model, status, risk_level, summary, steps, prompt_tokens, completion_tokens, "
    "cost_usd, error, data_key, top10_as_of, models_used"
)
REPORT_STATUSES = ("ok", "no_candidate")  # runs that produced a report (failed and capped runs did not)


def list_runs(conn: sqlite3.Connection, limit: int = 30) -> list[dict]:
    rows = conn.execute(f"SELECT {RUN_COLS} FROM fund_manager_runs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()  # nosec B608
    out = [dict(r) for r in rows]
    picks = _picks_by_run(conn, [r["id"] for r in out])
    for r in out:
        r["symbols"] = [p["symbol"] for p in picks.get(r["id"], [])]
    return out


def _picks_by_run(conn: sqlite3.Connection, ids: list[int]) -> dict[int, list[dict]]:
    if not ids:
        return {}
    rows = conn.execute(
        f"SELECT * FROM fund_manager_picks WHERE run_id IN ({','.join('?' * len(ids))}) ORDER BY run_id, rank",  # nosec B608
        ids,
    ).fetchall()
    out: dict[int, list[dict]] = {}
    for r in rows:
        d = dict(r)
        d["evidence"] = json.loads(d.pop("evidence_json") or "[]")
        out.setdefault(d["run_id"], []).append(d)
    return out


def get_run(conn: sqlite3.Connection, run_id: int, evaluate: bool = True) -> dict | None:
    row = conn.execute("SELECT * FROM fund_manager_runs WHERE id=?", (run_id,)).fetchone()
    if row is None:
        return None
    d = dict(row)
    d["report"] = json.loads(d.pop("report_json") or "null")
    d["trace"] = json.loads(d.pop("trace_json") or "[]")
    d["picks"] = _picks_by_run(conn, [run_id]).get(run_id, [])
    if evaluate and d["picks"]:
        mkt, _ = market_returns(conn)
        for p in d["picks"]:
            p["evaluation"] = evaluate_pick(repo.fetch_ohlcv(conn, p["symbol"], "D"), mkt, p)
    return d


def cached_run(conn: sqlite3.Connection, as_of: str | None) -> dict | None:
    """The saved report for this data day, whatever model wrote it: one paid report per trading day, reused until
    newer prices arrive."""
    if not as_of:
        return None
    row = conn.execute(
        f"SELECT {RUN_COLS} FROM fund_manager_runs WHERE as_of=? AND status IN ('ok','no_candidate') ORDER BY id DESC LIMIT 1",  # nosec B608
        (as_of,),
    ).fetchone()
    return dict(row) if row else None


def latest_report(conn: sqlite3.Connection) -> dict | None:
    """The newest run that produced a report (shown until a newer one exists)."""
    row = conn.execute(
        f"SELECT {RUN_COLS} FROM fund_manager_runs WHERE status IN ('ok','no_candidate') ORDER BY as_of DESC, id DESC LIMIT 1"  # nosec B608
    ).fetchone()
    return dict(row) if row else None


def attempts(conn: sqlite3.Connection, as_of: str | None, trigger: str | None = None) -> int:
    """Runs already started for this data day (any outcome), optionally only by one trigger."""
    q, args = "SELECT COUNT(*) FROM fund_manager_runs WHERE as_of=?", [as_of]
    if trigger:
        q, args = q + " AND trigger=?", args + [trigger]
    return int(conn.execute(q, args).fetchone()[0])


def typical_cost(conn: sqlite3.Connection, n: int = 5) -> float | None:
    """Average cost of the last n runs that produced a report: what one more run is likely to cost."""
    rows = conn.execute(
        "SELECT cost_usd FROM fund_manager_runs WHERE status IN ('ok','no_candidate') AND cost_usd > 0 ORDER BY id DESC LIMIT ?", (n,)
    ).fetchall()
    return round(sum(r[0] for r in rows) / len(rows), 4) if rows else None


def running_run(conn: sqlite3.Connection) -> int | None:
    row = conn.execute("SELECT id FROM fund_manager_runs WHERE status='running' ORDER BY id DESC LIMIT 1").fetchone()
    return row[0] if row else None


# ------------------------------------------------------------------------------------------------- evaluation
def evaluate_pick(prices, market, pick: dict) -> dict:
    """Returns after HORIZONS trading days and the stop/target outcome of one pick. `prices` are the share's daily bars
    (as stored now, so later corporate-action adjustments are applied to the recommendation price too)."""
    dates = prices["datetime"].astype(str).to_numpy()
    i0 = int(np.searchsorted(dates, pick["as_of"], side="right")) - 1
    if i0 < 0 or dates[i0] != pick["as_of"]:
        return {"status": "no_price", "days_since": 0}
    base = float(prices["close"].iloc[i0])
    scale = base / float(pick["entry_price"]) if pick.get("entry_price") else 1.0  # restates stop/target after a later adjustment
    after = prices.iloc[i0 + 1 :]
    out: dict = {"status": "ok", "days_since": int(len(after)), "returns": {}}
    for h in HORIZONS:
        if len(after) < h:
            out["returns"][str(h)] = None
            continue
        end_date = str(after["datetime"].iloc[h - 1])
        ret = float(after["close"].iloc[h - 1]) / base - 1
        window = market[(market.index > pick["as_of"]) & (market.index <= end_date)] if len(market) else market
        bench = float(np.prod(1 + window.fillna(0).to_numpy()) - 1) if len(window) else None
        out["returns"][str(h)] = {
            "ret_pct": _r(ret * 100),
            "benchmark_pct": _r(bench * 100) if bench is not None else None,
            "excess_pct": _r((ret - bench) * 100) if bench is not None else None,
        }
    stop = pick.get("stop_loss") and float(pick["stop_loss"]) * scale
    target = pick.get("target") and float(pick["target"]) * scale
    outcome = "pending" if len(after) < OUTCOME_DAYS else "neither"
    for j, bar in enumerate(after.head(OUTCOME_DAYS).itertuples(index=False), 1):
        if stop and bar.low <= stop:
            outcome = "stop"
        elif target and bar.high >= target:
            outcome = "target"
        else:
            continue
        out["outcome_day"] = j
        break
    out["outcome"] = outcome
    out["last_close"] = _r(float(prices["close"].iloc[-1]))
    out["ret_to_date_pct"] = _r((float(prices["close"].iloc[-1]) / base - 1) * 100)
    return out


def track_record(conn: sqlite3.Connection, limit_runs: int = 500) -> dict:
    """Hit rate, average return and average excess return over DSEX of every recommendation, per horizon."""
    rows = conn.execute(
        """SELECT p.* FROM fund_manager_picks p JOIN fund_manager_runs r ON r.id=p.run_id
           WHERE r.status='ok' ORDER BY p.as_of DESC, p.rank LIMIT ?""",
        (limit_runs * 3,),
    ).fetchall()
    mkt, label = market_returns(conn)
    prices: dict[str, object] = {}
    picks = []
    for r in rows:
        p = dict(r)
        if p["symbol"] not in prices:
            prices[p["symbol"]] = repo.fetch_ohlcv(conn, p["symbol"], "D")
        p["evaluation"] = evaluate_pick(prices[p["symbol"]], mkt, p)
        p.pop("evidence_json", None)
        picks.append(p)
    horizons = {}
    for h in HORIZONS:
        ev = [p["evaluation"]["returns"][str(h)] for p in picks if p["evaluation"].get("returns", {}).get(str(h))]
        rets = np.array([e["ret_pct"] for e in ev], dtype=float)
        exc = np.array([e["excess_pct"] for e in ev if e["excess_pct"] is not None], dtype=float)
        bench = np.array([e["benchmark_pct"] for e in ev if e["benchmark_pct"] is not None], dtype=float)
        horizons[f"{h}d"] = {
            "n": int(len(rets)),
            "hit_rate_pct": _r((rets > 0).mean() * 100, 1) if len(rets) else None,
            "avg_return_pct": _r(rets.mean()) if len(rets) else None,
            "avg_benchmark_pct": _r(bench.mean()) if len(bench) else None,
            "avg_excess_pct": _r(exc.mean()) if len(exc) else None,
            "beat_benchmark_pct": _r((exc > 0).mean() * 100, 1) if len(exc) else None,
        }
    outcomes = [p["evaluation"].get("outcome") for p in picks if p["evaluation"].get("status") == "ok"]
    decided = [o for o in outcomes if o in ("stop", "target", "neither")]
    return {
        "picks_evaluated": len(picks),
        "benchmark": label,
        "horizons": horizons,
        "outcomes": {
            "target_first": outcomes.count("target"),
            "stop_first": outcomes.count("stop"),
            "neither_in_10d": outcomes.count("neither"),
            "pending": outcomes.count("pending"),
            "target_rate_pct": _r(outcomes.count("target") / len(decided) * 100, 1) if decided else None,
        },
        "picks": picks,
    }
