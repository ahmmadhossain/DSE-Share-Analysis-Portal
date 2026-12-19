"""Backend API entry point."""

from __future__ import annotations

import asyncio
import hmac
import logging
import os
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from dse_core import proc_lock
from dse_core.db import get_connection, init_db

from . import http_cache, settings
from .routers import chart as chart_routes
from .routers import fund_manager as fund_manager_routes
from .routers import market as market_routes
from .routers import news as news_routes
from .routers import price_board as price_board_routes
from .routers import ranking as ranking_routes
from .routers import screener as screener_routes
from .routers import sectors as sector_routes
from .routers import stock as stock_routes
from .routers import tracker as tracker_routes
from .routers.api import router
from .services import analysis, data_summary, dse_csv, fund_manager, fund_manager_store, llm_client, price_board, updater
from .services.dse_archive import DSEArchiveClient
from .services.dse_company import DSECompanyClient
from .services.ml_client import LocalModelClient, ModelClient
from .services.ranking import config as ranking_config
from .services.ranking.jobs import RankingJob
from .services.result_cache import CacheBusy
from .services.scheduler import DailyUpdater, NewsUpdater
from .services.stockchartbd import StockChartBDClient

logging.basicConfig(level=settings.LOG_LEVEL, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("backend")


def prepare_database() -> None:
    """Create the schema, drop any old synthetic demo rows, and bulk-load dse_data.csv into an empty database."""
    conn = get_connection(settings.DB_PATH)
    try:
        init_db(conn)
        updater.purge_demo_data(conn)
        if not dse_csv.has_real_data(conn):
            if Path(settings.DSE_CSV_PATH).exists():
                log.info("no DSE data yet: importing %s (takes about a minute)", settings.DSE_CSV_PATH)
                dse_csv.import_dse_csv(conn, settings.DSE_CSV_PATH)
            elif settings.DSE_CSV_URL:
                # In the background so the API (and the host's health check) comes up straight away.
                threading.Thread(target=seed_from_url, name="seed-from-url", daemon=True).start()
            else:
                log.warning(
                    "no DSE data and %s not found: import it with scripts/import_dse_csv.py or the Data page", settings.DSE_CSV_PATH
                )
    finally:
        conn.close()


def seed_from_url() -> None:
    """Download DSE_CSV_URL to a temp file and bulk-import it (chunked, low memory)."""
    import os
    import tempfile

    tmp = tempfile.NamedTemporaryFile(prefix="dse_seed_", suffix=".bin", delete=False)
    tmp.close()
    conn = get_connection(settings.DB_PATH)
    try:
        log.info("no DSE data yet: downloading %s", settings.DSE_CSV_URL)
        dse_csv.download_to(settings.DSE_CSV_URL, tmp.name, settings.MAX_UPLOAD_BYTES, settings.ALLOW_PRIVATE_IMPORT_URLS)
        dse_csv.import_dse_csv(conn, tmp.name, label=settings.DSE_CSV_URL.rsplit("/", 1)[-1])
        analysis.clear_signal_cache()
    except Exception:
        log.exception("seeding from DSE_CSV_URL failed; import the file on the Data page instead")
    finally:
        conn.close()
        os.unlink(tmp.name)


def warm_views(conn) -> None:
    """Pre-build what every page load reads (ticker list, data status) and the price board. The board rests on the
    market snapshot, which also keys on the latest signals, so call this after any signal scan."""
    t0 = time.perf_counter()
    try:
        data_summary.warm(conn)
        price_board.warm(conn)
    except Exception:  # warming is an optimisation; the next request builds whatever is missing
        log.exception("view cache warm-up failed")
        return
    log.info("view caches warmed in %.1fs", time.perf_counter() - t0)


def warm_views_in_background() -> None:
    def job():
        conn = get_connection(settings.DB_PATH)
        try:
            warm_views(conn)
        finally:
            conn.close()

    threading.Thread(target=job, name="warm-view-cache", daemon=True).start()


def warm_cache(app: FastAPI, then_fund_manager: bool = False, only_if_missing: bool = False) -> None:
    """Precompute the full-market signal scan in the background and store it (signals, indicators and the shared
    signal_scans row), so visitors never trigger a ~400-share scan. `only_if_missing`: skip when the scan for the
    current data is already stored (start-up after a restart)."""

    def job():
        conn = get_connection(settings.DB_PATH)
        try:
            if only_if_missing and analysis.has_stored_scan(conn, app.state.model.predict, analysis.get_config()):
                log.info("signal scan for the current data already stored")
                return
            t0 = time.perf_counter()
            sigs, skipped = analysis.scan(
                conn, None, app.state.model.predict, settings.DEFAULT_CAPITAL, analysis.get_config(), persist=True
            )
            log.info("signal cache warmed: %s signals, %s skipped in %.0fs", len(sigs), len(skipped), time.perf_counter() - t0)
            warm_views(conn)
            if then_fund_manager:
                run_fund_manager(app, conn)
        finally:
            conn.close()

    threading.Thread(target=job, name="warm-signal-cache", daemon=True).start()


def run_fund_manager(app: FastAPI, conn=None) -> None:
    """FUND_MANAGER_AUTO_RUN: one scheduled report per data day. Called after each Top 10 cycle (so the report sees the
    day's list) or after the signal scan when the ranking job is off. Makes no model call when the latest prices already
    have a saved report or the day's scheduled attempt was made."""
    own = conn is None
    conn = conn or get_connection(settings.DB_PATH)
    try:
        _run_fund_manager(app, conn)
    finally:
        if own:
            conn.close()


def _run_fund_manager(app: FastAPI, conn) -> None:
    out = fund_manager.start(
        conn,
        settings.DB_PATH,
        app.state.llm_client,
        app.state.model.predict,
        settings.DEFAULT_CAPITAL,
        fund_manager.Limits.from_settings(settings),
        settings.FUND_MANAGER_RUNS_PER_HOUR,
        trigger="scheduled",
        background=False,
    )
    log.info("scheduled fund manager run: %s", out.get("status"))


def make_llm_client():
    try:
        client = llm_client.from_settings(settings)
    except llm_client.LLMError as exc:
        log.error("AI fund manager disabled: %s", exc)
        return None
    log.info("AI fund manager %s", f"enabled ({client.model})" if client else "off (no LLM_API_KEY)")
    return client


def after_update(app: FastAPI, auto_fm: bool) -> None:
    """After a successful DSE update: warm the signal cache, evaluate and remake the Top 10 list, then (auto_fm) make
    the day's fund manager report: after the Top 10 cycle when the ranking job runs, else after the signal scan."""
    job = getattr(app.state, "ranking_job", None)
    if settings.WARM_SIGNAL_CACHE or (auto_fm and not job):
        warm_cache(app, auto_fm and not job)  # warms the views after the scan
    else:
        warm_views_in_background()
    if job:
        job.trigger()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Several API worker processes (API_WORKERS) may start together: one at a time creates or migrates the schema and
    # imports the seed file, and exactly one, the "job leader", runs the background jobs (DSE update, signal scan,
    # ranking, news, model bootstrap). Every worker serves requests.
    init_lock = proc_lock.for_database(settings.DB_PATH, "init")
    init_lock.acquire()
    try:
        prepare_database()
    finally:
        init_lock.release()
    app.state.jobs_lock = proc_lock.for_database(settings.DB_PATH, "jobs")
    leader = app.state.jobs_lock.try_acquire()
    log.info("worker pid %s: %s", os.getpid(), "runs the background jobs" if leader else "serves requests only")
    # Embedded model: call it in-process rather than over HTTP into our own thread pool.
    app.state.model = LocalModelClient() if settings.EMBED_MODEL_SERVICE else ModelClient(settings.MODEL_URL, api_key=settings.API_KEY)
    app.state.source = StockChartBDClient(settings.STOCKCHARTBD_URL, settings.STOCKCHARTBD_HOURLY_BUDGET)
    app.state.dse_client_factory = lambda: DSEArchiveClient(settings.DSE_BASE_URL)
    app.state.llm_client = make_llm_client()
    auto_fm = settings.FUND_MANAGER_AUTO_RUN and app.state.llm_client is not None
    if leader:  # runs still marked running were cut off by the last shutdown
        conn = get_connection(settings.DB_PATH)
        try:
            fund_manager_store.fail_stale_runs(conn)
        finally:
            conn.close()
    app.state.ranking_job = RankingJob(settings.DB_PATH) if ranking_config.RANK_AUTO else None
    if app.state.ranking_job and auto_fm:  # also covers updates made outside the scheduler and a missed day at start-up
        app.state.ranking_job.after_cycle = lambda: run_fund_manager(app)
    app.state.scheduler = None
    if settings.AUTO_UPDATE:
        app.state.scheduler = DailyUpdater(
            settings.DB_PATH, app.state.dse_client_factory, settings.AUTO_UPDATE_TIME, on_success=lambda: after_update(app, auto_fm)
        )
        if leader:
            app.state.scheduler.start()
    if app.state.ranking_job and leader:
        app.state.ranking_job.start()
    app.state.news_client_factory = lambda: DSECompanyClient(settings.DSE_BASE_URL, gap_s=settings.NEWS_REQUEST_GAP_S)
    app.state.news_scheduler = None
    if settings.NEWS_AUTO_UPDATE:
        app.state.news_scheduler = NewsUpdater(
            settings.DB_PATH, app.state.news_client_factory, settings.NEWS_POLL_MINUTES, settings.NEWS_REFRESH_TIME, settings.NEWS_SYMBOLS
        )
        if leader:
            app.state.news_scheduler.start()
    # A manual "Refresh DSE data" (any worker) precomputes the new signals like the scheduled update does.
    app.state.after_manual_update = (lambda: warm_cache(app)) if settings.WARM_SIGNAL_CACHE else None
    if leader and settings.WARM_SIGNAL_CACHE:
        warm_cache(app, only_if_missing=True)  # also warms the views
    else:
        warm_views_in_background()
    if settings.EMBED_MODEL_SERVICE and leader:
        threading.Thread(target=bootstrap_embedded_model, name="model-bootstrap", daemon=True).start()
    yield
    if leader:
        for job in (app.state.scheduler, app.state.news_scheduler, app.state.ranking_job):
            if job:
                job.stop()
        app.state.jobs_lock.release()


def bootstrap_embedded_model() -> None:
    """Embedded mode: train once in the background if there is no model yet (same rule as model_app.bootstrap)."""
    from model_app import main as model_main
    from model_app.training import NotEnoughData

    if model_main.predictor.loaded:
        return
    time.sleep(30)  # let start-up (and any first import) settle first
    try:
        model_main.retrain()
        log.info("embedded model trained")
    except Exception as exc:  # HTTPException(422) when there is not enough data yet
        detail = getattr(exc, "detail", exc)
        if isinstance(exc, NotEnoughData) or getattr(exc, "status_code", None) in (409, 422):
            log.warning("starting without a model: %s", detail)
        else:
            log.exception("embedded model training failed")


app = FastAPI(
    title="DSE Signal Portal API",
    version="2.0.0",
    lifespan=lifespan,
    description="Multi-timeframe analysis, signals, risk plans and portfolio allocation for DSE shares, on real DSE "
    "daily data kept current from www.dse.com.bd. Decision support, not investment advice.",
)


if settings.EMBED_MODEL_SERVICE:
    from model_app.main import app as model_api  # noqa: E402  (optional dependency, embedded mode only)

    app.mount("/_model", model_api)


@app.middleware("http")
async def response_cache(request: Request, call_next):
    """Registered first, so it runs innermost: after the API key check, inside the access log and load shedding."""
    return await http_cache.serve(request, call_next)


# Reachable without the key: the container health check and the API docs (they hold no data).
OPEN_PATHS = frozenset({"/health", "/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"})


@app.middleware("http")
async def require_api_key(request: Request, call_next):
    """Opt-in access control (API_KEY). Registered before access_log, so refused requests are still logged."""
    if settings.API_KEY and request.method != "OPTIONS" and request.url.path not in OPEN_PATHS:
        given = request.headers.get("x-api-key", "")
        if not hmac.compare_digest(given.encode(), settings.API_KEY.encode()):
            return JSONResponse({"detail": "missing or wrong X-API-Key header"}, status_code=401)
    return await call_next(request)


@app.middleware("http")
async def access_log(request: Request, call_next):
    rid, start = uuid.uuid4().hex[:8], time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        log.exception("req=%s %s %s unhandled error", rid, request.method, request.url.path)
        raise
    log.info(
        "req=%s %s %s status=%s ms=%.1f", rid, request.method, request.url.path, response.status_code, (time.perf_counter() - start) * 1000
    )
    response.headers["X-Request-ID"] = rid
    return response


# Load shedding, per worker process. At most MAX_CONCURRENT_REQUESTS requests run at once; up to MAX_QUEUED_REQUESTS
# more wait, each at most QUEUE_TIMEOUT_S, and everything beyond gets 503 + Retry-After at once. Without it a burst
# queued thousands of requests whose visitors had long given up, and the API stayed unresponsive for minutes afterwards.
# Registered last, so it runs first: shed requests cost almost nothing.
_SLOTS = asyncio.Semaphore(settings.MAX_CONCURRENT_REQUESTS)
_queue = {"waiting": 0, "shed": 0}
UNLIMITED_PATHS = frozenset({"/health"})


def _overloaded(reason: str) -> JSONResponse:
    _queue["shed"] += 1
    return JSONResponse({"detail": f"server busy ({reason}); try again in a few seconds"}, status_code=503, headers={"Retry-After": "5"})


@app.middleware("http")
async def shed_load(request: Request, call_next):
    if request.url.path in UNLIMITED_PATHS:
        return await call_next(request)
    if _SLOTS.locked():
        if _queue["waiting"] >= settings.MAX_QUEUED_REQUESTS:
            return _overloaded("queue full")
        _queue["waiting"] += 1
        try:
            await asyncio.wait_for(_SLOTS.acquire(), timeout=settings.QUEUE_TIMEOUT_S)
        except TimeoutError:
            return _overloaded("queue wait too long")
        finally:
            _queue["waiting"] -= 1
    else:
        await _SLOTS.acquire()
    try:
        return await call_next(request)
    finally:
        _SLOTS.release()


@app.exception_handler(CacheBusy)
async def cache_busy(request: Request, exc: CacheBusy):
    """A long computation (the first full-market scan after new data) is already running for another visitor."""
    return JSONResponse({"detail": str(exc)}, status_code=503, headers={"Retry-After": "15"})


@app.get("/health", tags=["ops"])
def health(request: Request):
    return {
        "status": "ok",
        "model": request.app.state.model.health(),
        "worker": {
            "pid": os.getpid(),
            "job_leader": app.state.jobs_lock.held if hasattr(app.state, "jobs_lock") else None,
            "waiting": _queue["waiting"],
            "shed": _queue["shed"],
            "analysis_cache": analysis.RESPONSES.stats(),
            "response_cache": http_cache.CACHE.stats(),
        },
    }


app.include_router(router)
for feature in (
    chart_routes,
    fund_manager_routes,
    market_routes,
    news_routes,
    ranking_routes,
    sector_routes,
    price_board_routes,
    screener_routes,
    stock_routes,
    tracker_routes,
):
    app.include_router(feature.router)
