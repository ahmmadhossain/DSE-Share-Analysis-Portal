"""Sector performance API (feeds the sector heatmap)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from ..deps import get_conn
from ..services import market, sectors

router = APIRouter(prefix="/api/v1/market", tags=["market"])


@router.get("/sectors", summary="Sector performance: change %, breadth, turnover share and period returns")
def market_sectors(conn=Depends(get_conn)):
    try:
        return sectors.performance(conn)
    except market.NoMarketData as exc:
        raise HTTPException(404, str(exc))
