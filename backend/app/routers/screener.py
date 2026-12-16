"""Custom screener API with saved screens and presets."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import BaseModel, Field

from ..deps import get_conn
from ..services import market, screener

router = APIRouter(prefix="/api/v1", tags=["screener"])


class ScreenFilters(BaseModel):
    """Every field is optional; the screener keeps the shares that pass all the given ones."""

    model_config = {"extra": "forbid"}

    sectors: list[str] | None = Field(None, max_length=50)
    categories: list[Literal["A", "B", "N", "Z", "SME"]] | None = None
    signals: list[Literal["Buy", "Sell", "Hold", "Watchlist"]] | None = None
    symbols: list[str] | None = Field(None, max_length=500)
    price_min: float | None = Field(None, ge=0)
    price_max: float | None = Field(None, ge=0)
    change_pct_min: float | None = None
    change_pct_max: float | None = None
    rsi_min: float | None = Field(None, ge=0, le=100)
    rsi_max: float | None = Field(None, ge=0, le=100)
    min_rel_volume: float | None = Field(None, ge=0, description="Last session's volume / average of the previous 20 sessions")
    min_turnover_bdt: float | None = Field(None, ge=0)
    ret_7d_min: float | None = None
    ret_7d_max: float | None = None
    ret_30d_min: float | None = None
    ret_30d_max: float | None = None
    ret_365d_min: float | None = None
    ret_365d_max: float | None = None
    signal_score_min: float | None = Field(None, ge=0, le=100)
    within_pct_of_52w_high: float | None = Field(None, ge=0, le=100)
    within_pct_of_52w_low: float | None = Field(None, ge=0, le=1000)
    traded_today: bool = False


class ScreenRequest(BaseModel):
    filters: ScreenFilters = Field(default_factory=ScreenFilters)
    saved_name: str | None = Field(None, max_length=60, description="Run a saved screen or preset instead of `filters`")
    sort_by: str = "turnover_bdt"
    descending: bool = True
    limit: int = Field(200, ge=1, le=1000)


@router.post("/screener", summary="Filter all active shares by price, change, RSI, volume spike, sector, category, signal...")
def run_screener(req: ScreenRequest, conn=Depends(get_conn)):
    filters = req.filters.model_dump(exclude_none=True, exclude_defaults=True)
    if req.saved_name:
        saved = screener.get_screen(conn, req.saved_name)
        if saved is None:
            raise HTTPException(404, f"no saved screen named {req.saved_name!r}")
        filters = saved
    try:
        return {"filters": filters, **screener.run(conn, filters, req.sort_by, req.descending, req.limit)}
    except market.NoMarketData as exc:
        raise HTTPException(404, str(exc))
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@router.get("/screens", summary="Saved screens and built-in presets")
def list_screens(conn=Depends(get_conn)):
    return screener.list_screens(conn)


@router.put("/screens/{name}", summary="Save (or overwrite) a named screen")
def save_screen(
    filters: ScreenFilters,
    name: str = Path(..., min_length=1, max_length=60, pattern=r"^[\w .()%-]+$"),
    conn=Depends(get_conn),
):
    return screener.save_screen(conn, name, filters.model_dump(exclude_none=True, exclude_defaults=True))


@router.delete("/screens/{name}", status_code=204, summary="Delete a saved screen")
def delete_screen(name: str, conn=Depends(get_conn)):
    if not screener.delete_screen(conn, name):
        raise HTTPException(404, f"no saved screen named {name!r}")
