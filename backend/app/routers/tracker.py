"""Watchlist and portfolio tracker API (trade journal -> holdings with profit and loss)."""

from __future__ import annotations

from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from dse_core.config import SYMBOL_PATTERN

from ..deps import get_conn
from ..services import tracker
from .api import SYMBOL

router = APIRouter(prefix="/api/v1")
NAME_PATTERN = r"^[\w .-]+$"


def _name_query():  # a fresh Query per endpoint: FastAPI binds a shared instance to the first parameter name
    return Query("default", min_length=1, max_length=40, pattern=NAME_PATTERN)


class WatchRequest(BaseModel):
    symbol: str = Field(pattern=SYMBOL_PATTERN)
    list_name: str = Field("default", min_length=1, max_length=40, pattern=NAME_PATTERN)
    note: str | None = Field(None, max_length=200)


class TradeRequest(BaseModel):
    symbol: str = Field(pattern=SYMBOL_PATTERN)
    side: Literal["buy", "sell"]
    quantity: float = Field(gt=0, le=1e9)
    price: float = Field(gt=0, le=1e7, description="Price per share actually paid or received (BDT)")
    trade_date: date | None = Field(None, description="Default: today")
    fees: float = Field(0, ge=0, le=1e9, description="Commission and charges for this trade (BDT)")
    portfolio_name: str = Field("default", min_length=1, max_length=40, pattern=NAME_PATTERN)
    note: str | None = Field(None, max_length=200)


@router.get("/watchlist", tags=["watchlist"], summary="A watchlist with each share's latest price, change, RSI and signal")
def get_watchlist(list_name: str = _name_query(), conn=Depends(get_conn)):
    return tracker.watchlist(conn, list_name)


@router.post("/watchlist", tags=["watchlist"], status_code=201, summary="Add a share to a watchlist")
def add_to_watchlist(req: WatchRequest, conn=Depends(get_conn)):
    try:
        tracker.watch(conn, req.symbol, req.list_name, req.note)
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    return tracker.watchlist(conn, req.list_name)


@router.delete("/watchlist/{symbol}", tags=["watchlist"], status_code=204, summary="Remove a share from a watchlist")
def remove_from_watchlist(symbol: str = SYMBOL, list_name: str = _name_query(), conn=Depends(get_conn)):
    if not tracker.unwatch(conn, symbol, list_name):
        raise HTTPException(404, f"{symbol} is not on watchlist {list_name!r}")


@router.get("/holdings", tags=["portfolio tracker"], summary="Current holdings with average cost, market value and profit/loss")
def get_holdings(portfolio_name: str = _name_query(), conn=Depends(get_conn)):
    return tracker.holdings(conn, portfolio_name)


@router.get("/trades", tags=["portfolio tracker"], summary="The buy/sell journal behind the holdings")
def get_trades(portfolio_name: str = _name_query(), conn=Depends(get_conn)):
    return {"portfolio_name": portfolio_name, "trades": tracker.trades(conn, portfolio_name)}


@router.post("/trades", tags=["portfolio tracker"], status_code=201, summary="Record a buy or sell")
def record_trade(req: TradeRequest, conn=Depends(get_conn)):
    if req.trade_date and req.trade_date > date.today():
        raise HTTPException(422, "trade_date cannot be in the future")
    try:
        trade_id = tracker.add_trade(
            conn, req.portfolio_name, req.symbol, req.side, req.quantity, req.price, req.trade_date, req.fees, req.note
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    except tracker.TrackerError as exc:
        raise HTTPException(422, str(exc))
    return {"id": trade_id, **tracker.holdings(conn, req.portfolio_name)}


@router.delete("/trades/{trade_id}", tags=["portfolio tracker"], status_code=204, summary="Delete a trade from the journal")
def delete_trade(trade_id: int, conn=Depends(get_conn)):
    if not tracker.delete_trade(conn, trade_id):
        raise HTTPException(404, f"no trade with id {trade_id}")
