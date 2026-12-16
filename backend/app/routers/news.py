"""Company news, disclosures and financials from the DSE company pages, and how the price reacted to them."""

from __future__ import annotations

import threading
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from dse_core.db import get_connection

from .. import settings
from ..deps import get_conn
from ..services import company_data, company_insights, event_study
from .api import SYMBOL

router = APIRouter(prefix="/api/v1", tags=["news"])
EventType = Literal["earnings", "dividend", "corporate_action", "agm", "board_meeting", "rating", "price_sensitive", "notice"]
HORIZONS = Query(None, description="Trading-day horizons, repeat for several (default 1, 3, 5 and 10)")


def _known(conn, symbol: str) -> None:
    if not conn.execute("SELECT 1 FROM tickers WHERE symbol=?", (symbol,)).fetchone():
        raise HTTPException(404, f"unknown symbol {symbol}")


@router.get("/news", summary="News and disclosures from www.dse.com.bd, newest first (one share or the whole market)")
def news_feed(
    symbol: str | None = Query(None, max_length=30, description="DSE trading code; leave out for every share"),
    event_type: list[EventType] | None = Query(None, description="Repeat to pick several"),
    since: date | None = None,
    until: date | None = None,
    search: str | None = Query(None, max_length=60, description="Part of the title, text or code"),
    sentiment: Literal["positive", "negative", "neutral"] | None = None,
    limit: int = Query(200, ge=1, le=2000),
    conn=Depends(get_conn),
):
    try:
        return company_insights.news(
            conn,
            symbol.strip().upper() if symbol else None,
            event_type,
            since and since.isoformat(),
            until and until.isoformat(),
            search,
            sentiment,
            limit,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@router.get("/news/status", summary="How current the company data is, the schedule and the last runs (with errors)")
def news_status(request: Request, conn=Depends(get_conn)):
    sched = getattr(request.app.state, "news_scheduler", None)
    return company_data.status(conn) | {"auto_update": bool(sched), "schedule": sched.schedule() if sched else None}


class RefreshRequest(BaseModel):
    symbols: list[str] | None = Field(None, max_length=1000, description="Codes to re-read; leave out for every active share")
    force: bool = Field(False, description="Re-read even companies read in the last 20 hours")
    latest_only: bool = Field(False, description="Only read the market news feed (one request)")


def _run_refresh(db_path: str, factory, req: RefreshRequest) -> None:
    conn = get_connection(db_path)
    try:
        if req.latest_only:
            company_data.poll_latest(conn, factory())
        else:
            company_data.refresh_companies(conn, factory(), req.symbols, req.force, job="manual")
        event_study.clear_cache()
    finally:
        conn.close()


@router.post("/news/refresh", status_code=202, summary="Fetch news and financials now (runs in the background; poll /news/status)")
def news_refresh(request: Request, req: RefreshRequest | None = None):
    if company_data.state()["running"]:
        return {"status": "busy", "message": f"{company_data.state()['job']} is already running"}
    req = req or RefreshRequest()
    factory = request.app.state.news_client_factory
    threading.Thread(target=_run_refresh, args=(settings.DB_PATH, factory, req), name="dse-news-refresh", daemon=True).start()
    return {"status": "started", "message": "refresh started; poll GET /api/v1/news/status"}


@router.get("/company/{symbol}/financials", summary="EPS, NAV, P/E, dividends and interim results, set against our prices")
def company_financials(symbol: str = SYMBOL, conn=Depends(get_conn)):
    _known(conn, symbol)
    try:
        return company_insights.financials(conn, symbol)
    except company_insights.NoCompanyData as exc:
        raise HTTPException(404, str(exc))


@router.get("/company/{symbol}/events", summary="Price and volume reaction to each announcement, and the per-type event study")
def company_events(
    symbol: str = SYMBOL,
    horizons: list[int] | None = HORIZONS,
    event_type: list[EventType] | None = Query(None, description="Repeat to pick several; default all"),
    since: date | None = None,
    conn=Depends(get_conn),
):
    _known(conn, symbol)
    try:
        return event_study.symbol_events(conn, symbol, horizons, event_type, since and since.isoformat())
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@router.get("/events/study", summary="Event study pooled over every share: average price reaction per announcement type")
def events_study(
    horizons: list[int] | None = HORIZONS,
    event_type: list[EventType] | None = Query(None, description="Default: every type except routine notices"),
    since: date | None = Query(None, description="Default: three years ago"),
    symbol: list[str] | None = Query(None, description="Limit to these codes (repeat)"),
    conn=Depends(get_conn),
):
    try:
        return event_study.market_study(conn, horizons, event_type, since and since.isoformat(), symbol)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
