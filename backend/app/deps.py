from __future__ import annotations

from collections.abc import Iterator

from fastapi import Request

from dse_core.db import get_connection

from . import settings


def get_conn() -> Iterator:
    conn = get_connection(settings.DB_PATH)
    try:
        yield conn
    finally:
        conn.close()


def get_model(request: Request):
    return request.app.state.model


def get_source(request: Request):
    return request.app.state.source
