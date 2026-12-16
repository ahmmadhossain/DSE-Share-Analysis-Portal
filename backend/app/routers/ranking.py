"""Top 10 ranking model: the daily list, its track record, the walk-forward backtest and the model versions."""

from __future__ import annotations

import threading
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from dse_core.db import get_connection

from .. import settings
from ..deps import get_conn
from ..services.ranking import service, store

router = APIRouter(prefix="/api/v1/ranking", tags=["ranking"])


def _not_found(exc: Exception):
    raise HTTPException(404, str(exc))


@router.get("/top10", summary="The latest stored Top 10 (or the one made on `as_of`), with reasons and, once known, the outcome")
def top10(as_of: date | None = None, conn=Depends(get_conn)):
    try:
        return service.top10(conn, as_of and as_of.isoformat())
    except LookupError as exc:
        _not_found(exc)


@router.get("/previous", summary="The most recent list whose next session has been evaluated")
def previous(conn=Depends(get_conn)):
    out = service.previous(conn)
    if not out:
        raise HTTPException(404, "no list has been evaluated yet")
    return out


@router.get("/history", summary="Stored lists with their outcomes, newest first")
def history(since: date | None = None, limit_days: int = Query(30, ge=1, le=500), conn=Depends(get_conn)):
    df = store.lists(conn, since=since and since.isoformat())
    days = sorted(df["as_of"].unique(), reverse=True)[:limit_days]
    return {"lists": [service.top10(conn, d) for d in days]}


@router.get("/performance", summary="Live prediction rate and returns of the stored lists against the market")
def performance(days: int = Query(250, ge=5, le=2000), window: int = Query(20, ge=2, le=250), conn=Depends(get_conn)):
    return service.performance(conn, days, window)


@router.get("/backtest", summary="Walk-forward backtest (default: the one behind the production model) with daily rows")
def backtest(backtest_id: int | None = Query(None, ge=1), conn=Depends(get_conn)):
    try:
        return service.backtest_view(conn, backtest_id)
    except LookupError as exc:
        _not_found(exc)


@router.get("/backtests", summary="Summaries of every stored backtest, newest first")
def backtests(limit: int = Query(20, ge=1, le=200), conn=Depends(get_conn)):
    return {"backtests": store.backtests(conn, limit)}


@router.get("/models", summary="Model versions, with the metrics and the reason each was promoted or rejected")
def models(limit: int = Query(30, ge=1, le=200), conn=Depends(get_conn)):
    return {"models": store.models(conn, limit)}


@router.get("/status", summary="Job state, last runs (with errors), schedule and settings")
def status(request: Request, conn=Depends(get_conn)):
    job = getattr(request.app.state, "ranking_job", None)
    return service.status(conn) | {"auto": bool(job), "schedule": job.schedule() if job else None}


def _background(name: str, fn) -> None:
    def run():
        conn = get_connection(settings.DB_PATH)
        try:
            fn(conn)
        finally:
            conn.close()

    threading.Thread(target=run, name=name, daemon=True).start()


@router.post("/train", status_code=202, summary="Run the walk-forward backtest and train a new model now (background; poll /status)")
def train():
    if service.state()["running"]:
        return {"status": "busy", "message": f"{service.state()['job']} is already running"}
    _background("dse-ranking-train", lambda c: service.train(c, actor="user"))
    return {"status": "started", "message": "training started (several minutes); poll GET /api/v1/ranking/status"}


@router.post("/run", summary="Evaluate pending lists and make the list for the latest session now")
def run(conn=Depends(get_conn)):
    out = service.daily(conn, actor="user")
    if out.get("status") == "failed":
        raise HTTPException(500, out.get("message", "failed"))
    return out


@router.get("/agent", summary="Compact read-only view of the latest list, for tool-using agents")
def agent_view(conn=Depends(get_conn)):
    return service.top10_for_agent(conn)
