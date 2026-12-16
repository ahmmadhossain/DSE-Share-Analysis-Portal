"""SQLite reads and writes of the ranking module (tables: see schema v7 in core/dse_core/db/schema.sql)."""

from __future__ import annotations

import json
import math
import sqlite3
from datetime import datetime, timedelta, timezone

import pandas as pd

DHAKA = timezone(timedelta(hours=6))


def now() -> str:
    return datetime.now(DHAKA).strftime("%Y-%m-%d %H:%M:%S")


def _json(obj) -> str:
    def fix(v):
        if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
            return None
        if isinstance(v, dict):
            return {k: fix(x) for k, x in v.items()}
        if isinstance(v, (list, tuple)):
            return [fix(x) for x in v]
        if hasattr(v, "item"):  # numpy scalar
            return fix(v.item())
        return v

    return json.dumps(fix(obj))


def _num(v):
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) or math.isinf(f) else f


# --------------------------------------------------------------------------------------------- jobs
def job(conn: sqlite3.Connection, name: str, status: str, message: str, details: dict | None = None, started: str | None = None) -> None:
    conn.execute(
        """INSERT INTO rank_jobs (job, started_at, finished_at, status, message, details_json) VALUES (?,?,?,?,?,?)
           ON CONFLICT(job) DO UPDATE SET started_at=COALESCE(excluded.started_at, started_at), finished_at=excluded.finished_at,
             status=excluded.status, message=excluded.message, details_json=excluded.details_json""",
        (name, started, None if status == "running" else now(), status, message, _json(details) if details else None),
    )
    conn.commit()


def jobs(conn: sqlite3.Connection) -> dict:
    rows = conn.execute("SELECT job, started_at, finished_at, status, message, details_json FROM rank_jobs").fetchall()
    return {r["job"]: dict(r) | {"details": json.loads(r["details_json"]) if r["details_json"] else None} for r in rows}


# --------------------------------------------------------------------------------------------- backtests
def save_backtest(conn: sqlite3.Connection, result: dict) -> int:
    s = result["summary"]
    cur = conn.execute(
        "INSERT INTO rank_backtests (created_at, date_from, date_to, summary_json, folds_json) VALUES (?,?,?,?,?)",
        (now(), s.get("from"), s.get("to"), _json(s), _json(result.get("folds"))),
    )
    bid = int(cur.lastrowid)
    picks = result["picks"].sort_values(["date", "rank"]).groupby("date")["symbol"].apply(list)
    rows = []
    for r in result["daily"].itertuples(index=False):
        rows.append(
            (
                bid,
                r.date,
                *(
                    _num(getattr(r, c))
                    for c in (
                        "top_ret",
                        "top_open_ret",
                        "market_ret",
                        "market_vw_ret",
                        "excess",
                        "turnover_cost",
                        "net_ret",
                        "net_excess",
                        "ic",
                        "dsex_ret",
                    )
                ),
                int(r.n_picks),
                int(r.hits),
                int(r.ups),
                json.dumps(picks.get(r.date, [])),
            )
        )
    conn.executemany(
        """INSERT INTO rank_backtest_daily (backtest_id, date, top_ret, top_open_ret, market_ret, market_vw_ret, excess,
             turnover_cost, net_ret, net_excess, ic, dsex_ret, n_picks, hits, ups, picks) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        rows,
    )
    conn.commit()
    return bid


def backtest(conn: sqlite3.Connection, backtest_id: int | None = None) -> dict | None:
    if backtest_id:
        row = conn.execute("SELECT * FROM rank_backtests WHERE id=?", (backtest_id,)).fetchone()
    else:
        row = conn.execute("SELECT * FROM rank_backtests ORDER BY id DESC LIMIT 1").fetchone()
    if not row:
        return None
    return {
        "id": row["id"],
        "created_at": row["created_at"],
        "summary": json.loads(row["summary_json"]),
        "folds": json.loads(row["folds_json"]) if row["folds_json"] else [],
    }


def backtest_daily(conn: sqlite3.Connection, backtest_id: int) -> pd.DataFrame:
    df = pd.read_sql_query("SELECT * FROM rank_backtest_daily WHERE backtest_id=? ORDER BY date", conn, params=(backtest_id,))
    if not df.empty:
        df["picks"] = df["picks"].map(lambda s: json.loads(s) if s else [])
    return df


def backtests(conn: sqlite3.Connection, limit: int = 20) -> list[dict]:
    rows = conn.execute("SELECT id, created_at, date_from, date_to, summary_json FROM rank_backtests ORDER BY id DESC LIMIT ?", (limit,))
    out = []
    for r in rows:
        s = json.loads(r["summary_json"])
        keys = ("days", "mean_excess", "mean_net_excess", "hit_rate_beat_market", "rank_ic_mean", "p_value_vs_random", "significant")
        out.append({"id": r["id"], "created_at": r["created_at"], "from": r["date_from"], "to": r["date_to"]} | {k: s.get(k) for k in keys})
    return out


# --------------------------------------------------------------------------------------------- models
def save_model(
    conn: sqlite3.Connection,
    version: str,
    status: str,
    artifact: bytes,
    description: dict,
    metrics: dict,
    decision: str,
    backtest_id: int,
    train_from: str,
    train_to: str,
    n_rows: int,
) -> None:
    ts = now()
    if status == "production":
        conn.execute("UPDATE rank_models SET status='retired', retired_at=? WHERE status='production'", (ts,))
    conn.execute(
        """INSERT INTO rank_models (version, created_at, status, train_from, train_to, n_rows, backtest_id, description_json,
             metrics_json, decision, promoted_at, artifact) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            version,
            ts,
            status,
            train_from,
            train_to,
            n_rows,
            backtest_id,
            _json(description),
            _json(metrics),
            decision,
            ts if status == "production" else None,
            artifact,
        ),
    )
    conn.commit()


def production(conn: sqlite3.Connection, with_artifact: bool = False) -> dict | None:
    cols = (
        "*"
        if with_artifact
        else "version, created_at, status, train_from, train_to, n_rows, backtest_id, description_json, metrics_json, decision, promoted_at"
    )
    row = conn.execute(f"SELECT {cols} FROM rank_models WHERE status='production' ORDER BY promoted_at DESC LIMIT 1").fetchone()  # nosec B608
    return _model_row(row) if row else None


def _model_row(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["description"] = json.loads(d.pop("description_json") or "null")
    d["metrics"] = json.loads(d.pop("metrics_json") or "null")
    return d


def models(conn: sqlite3.Connection, limit: int = 30) -> list[dict]:
    rows = conn.execute(
        """SELECT version, created_at, status, train_from, train_to, n_rows, backtest_id, description_json, metrics_json, decision,
                  promoted_at, retired_at FROM rank_models ORDER BY created_at DESC LIMIT ?""",
        (limit,),
    ).fetchall()
    return [_model_row(r) for r in rows]


# --------------------------------------------------------------------------------------------- daily lists
def has_list(conn: sqlite3.Connection, as_of: str) -> bool:
    return conn.execute("SELECT 1 FROM top10_predictions WHERE as_of=? LIMIT 1", (as_of,)).fetchone() is not None


def save_list(conn: sqlite3.Connection, as_of: str, version: str, picks: pd.DataFrame, reasons: dict[str, list]) -> int:
    """Write a day's list once. INSERT only: a list already stored for `as_of` is left exactly as it was."""
    if has_list(conn, as_of):
        return 0
    rows = [
        (
            as_of,
            int(r.rank),
            r.symbol,
            version,
            float(r.score),
            _num(r.p_beat),
            _num(r.p_up),
            int(bool(r.high_confidence)),
            float(r.close),
            r.sector,
            r.category,
            _json(reasons.get(r.symbol, [])),
        )
        for r in picks.itertuples(index=False)
    ]
    conn.executemany(
        """INSERT INTO top10_predictions (as_of, rank, symbol, model_version, score, p_beat, p_up, high_confidence, close, sector,
             category, reasons_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        rows,
    )
    conn.commit()
    return len(rows)


def pending(conn: sqlite3.Connection) -> list[str]:
    """Lists not yet (fully) evaluated."""
    rows = conn.execute(
        """SELECT DISTINCT p.as_of FROM top10_predictions p
           LEFT JOIN top10_outcomes o ON o.as_of=p.as_of AND o.symbol=p.symbol WHERE o.symbol IS NULL ORDER BY p.as_of"""
    ).fetchall()
    return [r[0] for r in rows]


def save_outcomes(conn: sqlite3.Connection, rows: list[tuple]) -> int:
    conn.executemany(
        """INSERT OR IGNORE INTO top10_outcomes (as_of, symbol, eval_date, next_close, ret, market_ret, excess, beat, up, traded)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        rows,
    )
    conn.commit()
    return len(rows)


def lists(conn: sqlite3.Connection, as_of: str | None = None, since: str | None = None) -> pd.DataFrame:
    where, params = [], []
    if as_of:
        where.append("p.as_of = ?")
        params.append(as_of)
    if since:
        where.append("p.as_of >= ?")
        params.append(since)
    sql = """SELECT p.as_of, p.rank, p.symbol, p.model_version, p.score, p.p_beat, p.p_up, p.high_confidence, p.close,
                    p.sector, p.category, p.reasons_json, p.created_at, o.eval_date, o.next_close, o.ret, o.market_ret,
                    o.excess, o.beat, o.up, o.traded
             FROM top10_predictions p LEFT JOIN top10_outcomes o ON o.as_of=p.as_of AND o.symbol=p.symbol"""
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY p.as_of DESC, p.rank"
    return pd.read_sql_query(sql, conn, params=params)  # nosec B608: only fixed fragments are joined


def latest_as_of(conn: sqlite3.Connection) -> str | None:
    return conn.execute("SELECT MAX(as_of) FROM top10_predictions").fetchone()[0]
