"""Price board API: the last session of every active share, filtered and sorted."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query

from ..deps import get_conn
from ..services import market, price_board

router = APIRouter(prefix="/api/v1/market", tags=["market"])


@router.get("/price-board", summary="Every active share's last session: LTP, change, open/high/low, volume, value, trades")
def market_price_board(
    search: str | None = Query(None, max_length=60, description="Part of a code, company name or sector"),
    sector: list[str] | None = Query(None, description="Repeat to pick several sectors"),
    category: list[Literal["A", "B", "N", "Z", "SME"]] | None = Query(None, description="Repeat to pick several categories"),
    status: Literal["all", "gainers", "losers", "unchanged", "not_traded"] = "all",
    sort: Literal["symbol", "close", "change", "change_pct", "open", "high", "low", "volume", "value_mn", "trades", "sector"] = "symbol",
    order: Literal["asc", "desc"] = "asc",
    conn=Depends(get_conn),
):
    try:
        return price_board.board(conn, search, sector, category, status, sort, order == "desc")
    except market.NoMarketData as exc:
        raise HTTPException(404, str(exc))
