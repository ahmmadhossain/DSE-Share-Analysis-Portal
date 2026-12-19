"""Whole-response cache for the read-only market endpoints.

Most visitor traffic is the same few questions (the price board, the market overview, the signals list, popular
shares' analysis and charts) asked again and again between two DSE updates. Building and JSON-encoding those answers
costs 10-300 ms of CPU each time; this keeps the encoded bytes, keyed by the request URL and the version of the data
behind it, so a repeated question costs a dictionary lookup and three tiny SQL queries.

The version is `analysis.data_key` (last price write, adjustments, ticker metadata), the stored signal scan and the AI
model version: a new DSE update, import or retrained model makes every old entry unreachable, in every worker process,
without any explicit invalidation. Only successful GET answers of the endpoints in CACHEABLE are stored; anything that
depends on job state or user data (status pages, watchlists, trades, news, ranking jobs) is never cached."""

from __future__ import annotations

import threading
from collections import OrderedDict

from starlette.requests import Request
from starlette.responses import Response

from dse_core.db import get_connection

from . import settings
from .services import analysis

CACHEABLE_PREFIXES = (
    "/api/v1/analysis/",
    "/api/v1/chart/",
    "/api/v1/ohlcv/",
    "/api/v1/stats/",
    "/api/v1/seasonality/",
    "/api/v1/market/",
    "/api/v1/tickers",
    "/api/v1/signals",
)
DROP_HEADERS = {"x-request-id", "content-length"}


class ResponseCache:
    """LRU bounded by total body size."""

    def __init__(self, max_bytes: int):
        self.max_bytes, self.size = max_bytes, 0
        self._data: OrderedDict[tuple, tuple[int, list[tuple[str, str]], bytes]] = OrderedDict()
        self._lock = threading.Lock()
        self.hits = self.misses = 0

    def get(self, key: tuple):
        with self._lock:
            hit = self._data.get(key)
            if hit is not None:
                self._data.move_to_end(key)
                self.hits += 1
            else:
                self.misses += 1
            return hit

    def put(self, key: tuple, status: int, headers: list[tuple[str, str]], body: bytes) -> None:
        if len(body) > self.max_bytes // 8:  # one huge answer must not flush everything else
            return
        with self._lock:
            old = self._data.pop(key, None)
            if old is not None:
                self.size -= len(old[2])
            self._data[key] = (status, headers, body)
            self.size += len(body)
            while self.size > self.max_bytes and self._data:
                _, (_, _, b) = self._data.popitem(last=False)
                self.size -= len(b)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()
            self.size = 0

    def stats(self) -> dict:
        with self._lock:
            return {"entries": len(self._data), "mb": round(self.size / 2**20, 1), "hits": self.hits, "misses": self.misses}


CACHE = ResponseCache(int(settings.RESPONSE_CACHE_MB * 2**20))
analysis.CLEAR_HOOKS.append(CACHE.clear)  # e.g. after POST /model/train with a separate model service


def cacheable(request: Request) -> bool:
    return settings.RESPONSE_CACHE_MB > 0 and request.method == "GET" and request.url.path.startswith(CACHEABLE_PREFIXES)


def data_version(request: Request) -> tuple:
    conn = get_connection(settings.DB_PATH, read_only=True)
    try:
        scan = conn.execute("SELECT scan_id FROM signal_scans LIMIT 1").fetchone()
        model = getattr(request.app.state, "model", None)
        return (analysis.data_key(conn), scan[0] if scan else None, analysis.model_key(model.predict) if model else None)
    finally:
        conn.close()


async def serve(request: Request, call_next):
    """Middleware body: answer from the cache, or run the endpoint and keep a successful answer."""
    if not cacheable(request):
        return await call_next(request)
    key = (request.url.path, request.url.query, data_version(request))
    hit = CACHE.get(key)
    if hit is not None:
        status, headers, body = hit
        resp = Response(content=body, status_code=status)
        resp.raw_headers = [(k.encode(), v.encode()) for k, v in headers] + [(b"content-length", str(len(body)).encode())]
        resp.headers["X-Cache"] = "hit"
        return resp
    response = await call_next(request)
    if response.status_code != 200:
        return response
    body = b"".join([chunk async for chunk in response.body_iterator])
    headers = [(k, v) for k, v in response.headers.items() if k.lower() not in DROP_HEADERS]
    CACHE.put(key, response.status_code, headers, body)
    out = Response(content=body, status_code=response.status_code)
    out.raw_headers = [(k.encode(), v.encode()) for k, v in headers] + [(b"content-length", str(len(body)).encode())]
    out.headers["X-Cache"] = "miss"
    return out
