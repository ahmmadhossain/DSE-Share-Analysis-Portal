"""Cached summaries of the stored daily bars: the ticker list with bar counts and last dates, the synthetic row count,
the last real trading day and the stored part of /data/status.

Each of these scans all ~1.4 million price rows (about a second each), and the sidebar asks for them on every page
load. They only change when prices are written, so each result is kept until the data fingerprint changes. The
fingerprint takes a few milliseconds and catches every writer, including the stand-alone scripts:

* the ohlcv insert counter (AUTOINCREMENT's sqlite_sequence), which every new bar bumps;
* the newest ingest run (id, status, finish time, rows): every import, sync and DSE update records one, which also
  covers rows rewritten in place (e.g. synthetic rows replaced by the DSE file);
* the tickers table (count, active flags, last metadata change) and the price adjustments (count, newest).

In-memory databases are never cached (several of them would share one key)."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable
from typing import TypeVar

from dse_core.db import repository as repo

T = TypeVar("T")
UNTRADABLE = frozenset({"INDEX", "GOVDBT", "CB", "DB"})  # same set as repository.list_tickers(tradable_only=True)

_CACHE: dict[tuple[str, str], tuple[tuple, object]] = {}
_LOCK = threading.Lock()
_BUILDING: dict[tuple[str, str], threading.Lock] = {}


def _db_file(conn: sqlite3.Connection) -> str:
    for row in conn.execute("PRAGMA database_list"):
        if row[1] == "main":
            return row[2] or ""
    return ""


def fingerprint(conn: sqlite3.Connection) -> tuple:
    seq = conn.execute("SELECT seq FROM sqlite_sequence WHERE name='ohlcv'").fetchone()
    run = conn.execute("SELECT id, status, finished_at, rows_written FROM ingest_runs ORDER BY id DESC LIMIT 1").fetchone()
    tick = conn.execute("SELECT COUNT(*), SUM(is_active), SUM(is_active * rowid), MAX(updated_at) FROM tickers").fetchone()
    adj = conn.execute("SELECT COUNT(*), MAX(detected_at) FROM price_adjustments").fetchone()
    return (seq[0] if seq else None, tuple(run) if run else None, tuple(tick), tuple(adj))


def cached(conn: sqlite3.Connection, name: str, build: Callable[[], T]) -> T:
    """`build()` once per data fingerprint and database file. The fingerprint is read before building, so a write
    made while building only causes one extra rebuild, never a stale answer."""
    db = _db_file(conn)
    if not db:
        return build()
    key = fingerprint(conn)
    with _LOCK:
        hit = _CACHE.get((db, name))
        gate = _BUILDING.setdefault((db, name), threading.Lock())
    if hit and hit[0] == key:
        return hit[1]
    with gate:  # single-flight: concurrent page loads wait for one build instead of each scanning 1.4 M rows
        with _LOCK:
            hit = _CACHE.get((db, name))
        if hit and hit[0] == key:
            return hit[1]
        value = build()
        with _LOCK:
            _CACHE[(db, name)] = (key, value)
        return value


def clear() -> None:
    with _LOCK:
        _CACHE.clear()


def list_tickers(conn: sqlite3.Connection, include_inactive: bool = False, tradable_only: bool = False) -> list[dict]:
    """Same rows and order as repository.list_tickers; one cached scan serves every filter combination."""
    rows = cached(conn, "tickers", lambda: repo.list_tickers(conn, include_inactive=True))
    return [
        dict(t) for t in rows if (include_inactive or t["is_active"] == 1) and not (tradable_only and (t["asset_type"] or "") in UNTRADABLE)
    ]


def synthetic_row_count(conn: sqlite3.Connection) -> int:
    return cached(conn, "synthetic_rows", lambda: repo.synthetic_row_count(conn))


def last_daily_date(conn: sqlite3.Connection) -> str | None:
    """Newest real (not synthetic or derived) daily bar."""
    return cached(conn, "last_daily_date", lambda: repo.last_daily_date(conn))


def warm(conn: sqlite3.Connection) -> None:
    """Fill the caches the sidebar and the status panel read (call after a data update)."""
    from . import updater  # updater imports this module

    list_tickers(conn)
    synthetic_row_count(conn)
    last_daily_date(conn)
    updater.data_status(conn)
