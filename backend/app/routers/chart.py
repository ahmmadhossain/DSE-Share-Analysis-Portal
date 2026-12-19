"""Interactive chart API: candles, indicator overlays and panels, and the engines' overlays for one share."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query

from dse_core.config import get_config

from ..deps import get_conn, get_model
from ..services import analysis, chart, market, seasonality
from ..services.ml_client import ModelClient
from .api import ADJUSTED, SYMBOL

router = APIRouter(prefix="/api/v1", tags=["analysis"])


@router.get("/chart/{symbol}", summary="Chart data: candles, MA/EMA/Bollinger, RSI, MACD, volume, swings, Fibonacci, signals")
def symbol_chart(
    symbol: str = SYMBOL,
    timeframe: Literal["D", "W", "M"] = Query("D", description="Daily, Weekly or Monthly (no intraday DSE data is stored)"),
    limit: int = Query(500, ge=20, le=10000, description="Bars to return, newest last"),
    adjusted: bool = ADJUSTED,
    sma: list[int] | None = Query(None, description="SMA periods, repeat for several (default 50 and 200)"),
    ema: list[int] | None = Query(None, description="EMA periods, repeat for several (default 20 and 50)"),
    bb_period: int = Query(20, ge=2, le=400, description="Bollinger Band period"),
    bb_std: float = Query(2.0, ge=0.5, le=4.0, description="Bollinger Band width in standard deviations"),
    engine: bool = Query(True, description="false: skip the engine run (no Fibonacci, current signal, stop or targets)"),
    conn=Depends(get_conn),
    model: ModelClient = Depends(get_model),
):
    cfg = get_config()
    key = (
        "chart",
        symbol,
        timeframe,
        limit,
        adjusted,
        tuple(sma or ()) if sma is not None else None,
        tuple(ema or ()) if ema is not None else None,
        bb_period,
        bb_std,
        engine,
        analysis.data_key(conn),
        analysis.cfg_key(cfg),
        analysis.model_key(model.predict),
    )
    try:
        return analysis.RESPONSES.get_or_compute(
            key,
            lambda: chart.chart(
                conn, symbol, timeframe, limit, adjusted, sma, ema, bb_period, bb_std, engine, model.predict if engine else None, cfg
            ),
        )
    except analysis.UnknownSymbol:
        raise HTTPException(404, f"unknown symbol {symbol}")
    except market.NoMarketData as exc:
        raise HTTPException(404, str(exc))
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@router.get("/seasonality/{symbol}", summary="Price seasonality: each month's move, year by year, with the best month")
def symbol_seasonality(
    symbol: str = SYMBOL,
    years: int = Query(5, ge=seasonality.MIN_YEARS, le=seasonality.MAX_YEARS, description="Most recent calendar years to compare"),
    conn=Depends(get_conn),
):
    try:
        return seasonality.seasonality(conn, symbol, years)
    except analysis.UnknownSymbol:
        raise HTTPException(404, f"unknown symbol {symbol}")
    except market.NoMarketData as exc:
        raise HTTPException(404, str(exc))
