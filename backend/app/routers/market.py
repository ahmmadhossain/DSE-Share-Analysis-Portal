"""Market Overview API: top movers, breadth, most traded, 52-week extremes and period returns."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query

from ..deps import get_conn
from ..services import market

router = APIRouter(prefix="/api/v1/market", tags=["market"])


@router.get("/overview", summary="Top gainers/losers, most traded, breadth, 52-week extremes, period returns")
def market_overview(top: int = Query(10, ge=1, le=50, description="Rows per list"), conn=Depends(get_conn)):
    try:
        return market.overview(conn, top)
    except market.NoMarketData as exc:
        raise HTTPException(404, str(exc))
