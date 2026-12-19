from __future__ import annotations

from collections.abc import Iterator

from fastapi import Request

from dse_core.db import get_connection

from . import settings

READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def get_conn(request: Request) -> Iterator:
    """One SQLite connection per request. GET requests get a read-only one (PRAGMA query_only): in WAL mode readers never
    block each other or the writer, and a read can never take the single write lock that made busy pages fail with
    'database is locked'."""
    conn = get_connection(settings.DB_PATH, read_only=request.method in READ_METHODS)
    try:
        yield conn
    finally:
        conn.close()


def get_model(request: Request):
    return request.app.state.model


def get_source(request: Request):
    return request.app.state.source
