"""AI fund manager API: start a run, read reports, history and the agent's track record.

Running the agent spends money with the configured model provider, so a report is made at most once per data day and
saved: GET /fund-manager/latest and the page show the saved report, and POST /fund-manager/run makes no model call while
no newer prices have arrived. A manual run needs confirm_cost=true, is rate limited (FUND_MANAGER_RUNS_PER_HOUR) and
allows one run at a time. Like every other endpoint it sits behind API_KEY when that is set."""

from __future__ import annotations

from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from dse_core.db import repository as repo

from .. import settings
from ..deps import get_conn
from ..services import fund_manager, fund_manager_store

router = APIRouter(prefix="/api/v1/fund-manager", tags=["AI fund manager"])


class RunRequest(BaseModel):
    confirm_cost: bool = Field(
        False,
        description="Confirms that a new report makes paid model calls. Without it the answer is confirm_required. "
        "It never forces a second report for the same data: while no newer prices exist the saved report is returned.",
    )
    force: bool = Field(False, description="Deprecated alias of confirm_cost (no longer re-runs unchanged data)")


@router.get("/status", summary="Whether the AI fund manager is configured, its limits, and the latest run")
def fm_status(request: Request, conn=Depends(get_conn)):
    client = getattr(request.app.state, "llm_client", None)
    runs = fund_manager_store.list_runs(conn, 1)
    fresh = fund_manager.freshness(conn, client)
    return {
        "configured": client is not None,
        "model": getattr(client, "final_model", None) or settings.LLM_MODEL or None,
        "research_model": getattr(client, "research_model", None) or settings.LLM_RESEARCH_MODEL or settings.LLM_MODEL or None,
        "fallback_models": settings.LLM_FALLBACK_MODELS,
        "popular_model": picker.info() if (picker := getattr(client, "picker", None)) is not None else None,
        "provider_host": urlparse(settings.LLM_BASE_URL).hostname if settings.LLM_BASE_URL else None,
        "running": fund_manager.is_running(),
        "data_as_of": repo.last_daily_date(conn),
        "limits": {
            "max_steps": settings.FUND_MANAGER_MAX_STEPS,
            "max_cost_usd": settings.FUND_MANAGER_MAX_COST_USD,
            "max_tokens": settings.FUND_MANAGER_MAX_TOKENS,
            "runs_per_hour": settings.FUND_MANAGER_RUNS_PER_HOUR,
        },
        "auto_run": settings.FUND_MANAGER_AUTO_RUN,
        "last_run": runs[0] if runs else None,
        "saved_report": fresh["saved_report"],
        "is_current": fresh["is_current"],
        "new_data_since_report": fresh["new_data_since_report"],
        "refresh_allowed": fresh["refresh_allowed"],
        "refresh_reason": fresh["refresh_reason"],
        "estimated_cost_usd": fresh["estimated_cost_usd"],
        "data": fresh["data"],
        "disclaimer": fund_manager.DISCLAIMER,
    }


@router.post("/run", status_code=202, summary="Start an analysis (background; poll /fund-manager/runs/{id})")
def fm_run(request: Request, req: RunRequest | None = None, conn=Depends(get_conn)):
    req = req or RunRequest()
    client = getattr(request.app.state, "llm_client", None)
    out = fund_manager.start(
        conn,
        settings.DB_PATH,
        client,
        request.app.state.model.predict,
        settings.DEFAULT_CAPITAL,
        fund_manager.Limits.from_settings(settings),
        settings.FUND_MANAGER_RUNS_PER_HOUR,
        trigger="user",
        confirm_cost=req.confirm_cost or req.force,
    )
    if out["status"] == "not_configured":
        raise HTTPException(503, out["message"])
    if out["status"] == "rate_limited":
        raise HTTPException(429, out["message"])
    return out


@router.get("/latest", summary="The saved report to show (no model call), with the data it was made from and whether newer data exists")
def fm_latest(request: Request, conn=Depends(get_conn)):
    fresh = fund_manager.freshness(conn, getattr(request.app.state, "llm_client", None))
    saved = fresh.pop("saved_report")
    fresh["run"] = fund_manager_store.get_run(conn, saved["id"]) if saved else None
    return fresh | {"disclaimer": fund_manager.DISCLAIMER}


@router.get("/runs", summary="Past runs, newest first")
def fm_runs(limit: int = Query(30, ge=1, le=200), conn=Depends(get_conn)):
    return {"runs": fund_manager_store.list_runs(conn, limit)}


@router.get("/runs/{run_id}", summary="One run: the report, the picks with how they did since, and the tool-call trace")
def fm_run_detail(run_id: int, conn=Depends(get_conn)):
    run = fund_manager_store.get_run(conn, run_id)
    if run is None:
        raise HTTPException(404, f"no run with id {run_id}")
    return run


@router.get("/track-record", summary="Hit rate, average return and excess return over DSEX of every recommendation")
def fm_track_record(conn=Depends(get_conn)):
    return fund_manager_store.track_record(conn) | {"disclaimer": fund_manager.DISCLAIMER}
