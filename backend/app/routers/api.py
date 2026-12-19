"""HTTP layer only: validation, status codes, delegation to services."""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import zipfile
from datetime import date
from typing import Literal

import pandas as pd
from fastapi import APIRouter, Depends, File, HTTPException, Path, Query, Request, UploadFile
from pydantic import BaseModel, Field

from dse_core.config import SYMBOL_PATTERN, get_config
from dse_core.db import get_connection
from dse_core.db import repository as repo
from dse_core.instruments import INDEX_CODES

from .. import settings
from ..deps import get_conn, get_model, get_source
from ..services import adjustments, analysis, data_summary, dse_csv, ingestion, price_board, updater
from ..services.ingestion import SYMBOL_RE
from ..services.ml_client import ModelClient, ModelServiceError

LISTED_INDICES = ("00DSEX", "00DS30")  # the indices offered next to the shares, DSEX first

log = logging.getLogger("backend.api")
router = APIRouter(prefix="/api/v1")

SYMBOL = Path(..., pattern=SYMBOL_PATTERN, description="DSE trading code, e.g. GP or AMCL(PRAN)")
Timeframe = Literal["M", "W", "D", "H"]


class PortfolioRequest(BaseModel):
    capital: float = Field(gt=0, le=1e12, description="Investable capital in BDT")
    symbols: list[str] | None = Field(None, max_length=500, description="Restrict to these symbols (default: all)")
    max_holdings: int | None = Field(None, ge=1, le=50)
    max_position_pct: float | None = Field(None, gt=0, le=100)
    allocation_mode: Literal["equal", "confidence_weighted"] | None = None
    save: bool = False
    portfolio_name: str = Field("default", min_length=1, max_length=40, pattern=r"^[\w .-]+$")


@router.get("/tickers", tags=["data"])
def tickers(tradable_only: bool = True, include_inactive: bool = False, include_indices: bool = False, conn=Depends(get_conn)):
    """Shares available for analysis. By default: active (traded in the last 120 days) and tradable (no indices/bonds).
    `include_indices` puts the DSEX and DS30 indices at the top of the list, whatever their last date (DSES and DSMEX are
    left out: the portal does not track them)."""
    rows = data_summary.list_tickers(conn, include_inactive=include_inactive, tradable_only=tradable_only)
    if include_indices:
        indices = [t for t in data_summary.list_tickers(conn, include_inactive=True) if t["symbol"] in LISTED_INDICES]
        indices.sort(key=lambda t: LISTED_INDICES.index(t["symbol"]))
        rows = indices + [t for t in rows if t["symbol"] not in INDEX_CODES]
    return {
        "tickers": rows,
        "synthetic_rows": data_summary.synthetic_row_count(conn),
        "last_date": data_summary.last_daily_date(conn),
    }


@router.get("/data/status", tags=["data"], summary="How current the DSE data is, and the updater's state")
def data_status(conn=Depends(get_conn)):
    return updater.data_status(conn)


class UpdateRequest(BaseModel):
    end_date: date | None = Field(None, description="Fetch up to this date (default and maximum: today, Asia/Dhaka)")
    start_date: date | None = Field(None, description="Override the start (default: a few days before the last stored date)")


def _run_update(db_path: str, factory, req: UpdateRequest, after_update=None) -> None:
    conn = get_connection(db_path)
    try:
        res = updater.update_to_date(conn, factory(), end=req.end_date, start=req.start_date, actor="user")
        if res.get("status") == "ok" and res.get("rows_written"):
            analysis.clear_signal_cache()
        if res.get("status") == "ok":
            if after_update:  # precompute the signal scan and warm the views, as after a scheduled update
                after_update()
                return
            try:  # the first page load and price board visit after an update are then instant
                data_summary.warm(conn)
                price_board.warm(conn)
            except Exception:
                log.exception("view cache warm-up failed")
    finally:
        conn.close()


@router.post(
    "/data/update",
    tags=["data"],
    status_code=202,
    summary="Fetch new DSE daily bars up to today (runs in the background; poll /data/status)",
)
def data_update(request: Request, req: UpdateRequest | None = None):
    if updater.status(settings.DB_PATH)["running"]:
        return {"status": "busy", "message": "an update is already running"}
    req = req or UpdateRequest()
    after = getattr(request.app.state, "after_manual_update", None)
    threading.Thread(
        target=_run_update, args=(settings.DB_PATH, request.app.state.dse_client_factory, req, after), name="dse-update", daemon=True
    ).start()
    return {"status": "started", "message": "update started; poll GET /api/v1/data/status"}


@router.post("/data/import-dse-file", tags=["data"], summary="(Re)import the historical dse_data.csv mounted on the server")
def import_dse_file(conn=Depends(get_conn)):
    try:
        out = dse_csv.import_dse_csv(conn, settings.DSE_CSV_PATH)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc))
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    analysis.clear_signal_cache()
    return out


class SyncRequest(BaseModel):
    symbols: list[str] = Field(min_length=1, max_length=100, description="DSE trading codes, e.g. ['GP', 'BRACBANK']")
    limit: int = Field(500, ge=20, le=2000, description="Daily bars to request per symbol")


@router.post("/data/sync", tags=["data"], summary="Fetch daily history from the StockChartBD API")
def sync(req: SyncRequest, conn=Depends(get_conn), client=Depends(get_source)):
    bad = [x for x in req.symbols if not SYMBOL_RE.match(x)]
    if bad:
        raise HTTPException(422, f"invalid symbols: {bad}")
    return ingestion.sync_symbols(conn, client, req.symbols, req.limit)


_COPY_CHUNK = 1 << 20  # 1 MiB


def _save_upload(file: UploadFile, dest) -> int:
    """Copy the upload to `dest` in chunks, stopping with 413 once it passes MAX_UPLOAD_BYTES. Returns the byte count."""
    size = 0
    while chunk := file.file.read(_COPY_CHUNK):
        size += len(chunk)
        if size > settings.MAX_UPLOAD_BYTES:
            raise HTTPException(413, f"file larger than {settings.MAX_UPLOAD_BYTES:,} bytes (MAX_UPLOAD_BYTES)")
        dest.write(chunk)
    dest.flush()
    return size


@router.post(
    "/data/import",
    tags=["data"],
    status_code=201,
    summary="Upload a daily-price CSV (up to MAX_UPLOAD_BYTES; the full dse_data.csv is accepted)",
)
def import_csv(
    file: UploadFile = File(
        ..., description="CSV: Date,Scrip,Open,High,Low,Close,Volume or symbol,date,open,high,low,close,volume[,name,sector]"
    ),
    conn=Depends(get_conn),
):
    # A sync endpoint runs in FastAPI's thread pool, so a long bulk import never blocks the event loop.
    tmp = tempfile.NamedTemporaryFile(prefix="dse_upload_", suffix=".csv", delete=False)
    try:
        with tmp:
            _save_upload(file, tmp)
        return _import_saved_file(conn, tmp.name, file.filename or "upload.csv")
    finally:
        os.unlink(tmp.name)


def _import_saved_file(conn, path: str, label: str) -> dict:
    """Import a CSV (or .csv.gz / .zip) already saved on disk. DSE-layout files above SMALL_UPLOAD_BYTES take the
    chunked bulk path, which keeps memory low; small files take the row-by-row validator."""
    csv_path = path
    try:
        try:
            csv_path = str(dse_csv.decompress_if_needed(path))
        except (OSError, EOFError, zipfile.BadZipFile, ValueError) as exc:
            raise HTTPException(422, f"could not unpack the file: {exc}")
        size = os.path.getsize(csv_path)
        with open(csv_path, "rb") as fh:
            header = fh.readline().decode("utf-8-sig", errors="replace")
        try:
            if dse_csv.looks_like_dse_csv(header) and size > settings.SMALL_UPLOAD_BYTES:
                # Large file in the DSE layout (e.g. the complete dse_data.csv): chunked bulk upsert, idempotent.
                out = dse_csv.import_dse_csv(conn, csv_path, label=label)
            else:
                with open(csv_path, encoding="utf-8-sig") as fh:
                    out = ingestion.import_csv(conn, fh.read())
        except UnicodeDecodeError:
            raise HTTPException(422, "file must be UTF-8 text")
        except (ValueError, pd.errors.ParserError) as exc:
            raise HTTPException(422, str(exc))
        analysis.clear_signal_cache()
        return out
    finally:
        if csv_path != path and os.path.exists(csv_path):
            os.unlink(csv_path)


class ImportUrlRequest(BaseModel):
    url: str = Field(description="https:// link to a CSV, .csv.gz or .zip, e.g. a GitHub release asset of dse_data.csv.gz")


@router.post(
    "/data/import-url",
    tags=["data"],
    status_code=201,
    summary="Download a daily-price CSV (.csv, .csv.gz or .zip) from a URL and import it",
)
def import_url(req: ImportUrlRequest, conn=Depends(get_conn)):
    """For hosts where uploading a 90 MB file through the browser is unreliable (slow links, small servers):
    the server downloads the file straight to disk and imports it in chunks."""
    tmp = tempfile.NamedTemporaryFile(prefix="dse_url_", suffix=".bin", delete=False)
    tmp.close()
    try:
        try:
            dse_csv.download_to(req.url, tmp.name, settings.MAX_UPLOAD_BYTES, settings.ALLOW_PRIVATE_IMPORT_URLS)
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        except OSError as exc:
            raise HTTPException(502, f"download failed: {exc}")
        return _import_saved_file(conn, tmp.name, req.url.rsplit("/", 1)[-1] or "download.csv")
    finally:
        os.unlink(tmp.name)


ADJUSTED = Query(True, description="false: undo the corporate actions recorded by the DSE updater (prices as traded)")


@router.get("/ohlcv/{symbol}", tags=["data"])
def ohlcv(
    symbol: str = SYMBOL,
    timeframe: Timeframe = "D",
    limit: int = Query(250, ge=1, le=5000),
    adjusted: bool = ADJUSTED,
    conn=Depends(get_conn),
):
    df = analysis.fetch_bars(conn, symbol, timeframe).tail(limit)
    if df.empty:
        raise HTTPException(404, f"no {timeframe} bars for {symbol}")
    if not adjusted:
        df = adjustments.unadjust(df, adjustments.load(conn, symbol))
    return {"symbol": symbol, "timeframe": timeframe, "adjusted": adjusted, "bars": df.to_dict(orient="records")}


@router.get("/analysis/{symbol}", tags=["analysis"])
def analyse(
    symbol: str = SYMBOL,
    timeframe: Timeframe = "D",
    limit: int = Query(250, ge=20, le=2000),
    capital: float = Query(settings.DEFAULT_CAPITAL, gt=0, le=1e12),
    adjusted: bool = ADJUSTED,
    conn=Depends(get_conn),
    model: ModelClient = Depends(get_model),
):
    cfg = get_config()

    def compute():
        result = analysis.run_analysis(conn, symbol, model.predict, capital, cfg, persist=False)
        return analysis.to_response(symbol, result, timeframe, limit, None if adjusted else adjustments.load(conn, symbol))

    # Same share, settings and data version: the same answer, computed once (see services/result_cache.py).
    key = (
        "analysis",
        symbol,
        timeframe,
        limit,
        round(capital, 2),
        adjusted,
        analysis.data_key(conn),
        analysis.cfg_key(cfg),
        cfg.get("portfolio") and json.dumps(cfg["portfolio"], sort_keys=True),
        analysis.model_key(model.predict),
    )
    try:
        return analysis.RESPONSES.get_or_compute(key, compute)
    except analysis.UnknownSymbol:
        raise HTTPException(404, f"unknown symbol {symbol}")
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@router.get("/signals", tags=["analysis"])
def signals(
    action: Literal["Buy", "Sell", "Hold", "Watchlist"] | None = None, conn=Depends(get_conn), model: ModelClient = Depends(get_model)
):
    sigs, skipped = analysis.scan(conn, None, model.predict, settings.DEFAULT_CAPITAL, get_config())
    if action:
        sigs = [s for s in sigs if s["action"] == action]
    sigs.sort(key=lambda s: s["score"], reverse=True)
    return {"signals": sigs, "skipped": skipped}


@router.post("/portfolio/plan", tags=["portfolio"])
def portfolio_plan(req: PortfolioRequest, conn=Depends(get_conn), model: ModelClient = Depends(get_model)):
    return analysis.portfolio_plan(conn, req.model_dump(), model.predict, get_config())


@router.get("/portfolio", tags=["portfolio"])
def portfolio(name: str = "default", conn=Depends(get_conn)):
    return {"portfolio_name": name, "positions": analysis.saved_portfolio(conn, name)}


@router.get("/model/info", tags=["model"])
def model_info(model: ModelClient = Depends(get_model)):
    try:
        return model.info()
    except ModelServiceError as exc:
        raise HTTPException(503 if "unreachable" in str(exc) else 404, str(exc))


@router.post("/model/train", tags=["model"])
def model_train(model: ModelClient = Depends(get_model), conn=Depends(get_conn)):
    """Training on the full DSE universe takes a few minutes."""
    repo.log_audit(conn, "model_train_requested", None, actor="user")
    try:
        out = model.train()
        analysis.clear_signal_cache()
        return out
    except ModelServiceError as exc:
        raise HTTPException(503 if "unreachable" in str(exc) else 422, str(exc))


@router.get("/audit", tags=["ops"])
def audit(limit: int = Query(50, ge=1, le=500), conn=Depends(get_conn)):
    return {"events": repo.recent_audit(conn, limit)}
