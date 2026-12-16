"""Stock page API: 52-week range, period returns and liquidity of one share, adjusted or as traded."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query

from ..deps import get_conn
from ..services import market, stock_stats
from .api import SYMBOL

router = APIRouter(prefix="/api/v1", tags=["market"])


@router.get("/stats/{symbol}", summary="52-week high/low, returns (7d to 1y, YTD) and liquidity of one share")
def symbol_stats(
    symbol: str = SYMBOL,
    adjusted: bool = Query(True, description="false: undo the corporate actions recorded by the DSE updater (prices as traded)"),
    conn=Depends(get_conn),
):
    try:
        return stock_stats.symbol_stats(conn, symbol, adjusted)
    except market.NoMarketData as exc:
        raise HTTPException(404, str(exc))
