"""All SQL lives here. Raw data (ohlcv) is separate from every computed table."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable

import pandas as pd

from .validation import Bar, validate_bar


def upsert_ticker(conn: sqlite3.Connection, symbol: str, name: str | None = None, sector: str | None = None) -> None:
    conn.execute(
        """INSERT INTO tickers (symbol, name, sector) VALUES (?,?,?)
           ON CONFLICT(symbol) DO UPDATE SET name=COALESCE(excluded.name, name),
             sector=COALESCE(excluded.sector, sector), updated_at=datetime('now')""",
        (symbol, name, sector),
    )


def upsert_ohlcv(conn: sqlite3.Connection, bars: Iterable[Bar]) -> tuple[int, int]:
    """Validate then upsert with ON CONFLICT DO UPDATE (never REPLACE, which would cascade-delete indicator rows)."""
    written = rejected = 0
    for b in bars:
        reason = validate_bar(b)
        if reason:
            rejected += 1
            log_audit(
                conn,
                "validation_reject",
                f"{b.symbol}/{b.timeframe}",
                {"datetime": b.datetime, "reason": reason, "source": b.source},
                commit=False,
            )
            continue
        conn.execute(
            """INSERT INTO ohlcv (symbol, timeframe, datetime, open, high, low, close, volume, source)
               VALUES (?,?,?,?,?,?,?,?,?)
               ON CONFLICT(symbol, timeframe, datetime) DO UPDATE SET open=excluded.open, high=excluded.high,
                 low=excluded.low, close=excluded.close, volume=excluded.volume, source=excluded.source,
                 fetched_at=datetime('now')""",
            (b.symbol, b.timeframe, b.datetime, b.open, b.high, b.low, b.close, b.volume, b.source),
        )
        written += 1
    conn.commit()
    return written, rejected


OHLCV_COLUMNS = ["datetime", "open", "high", "low", "close", "volume", "source"]
_PRICE_COLUMNS = {c: "float64" for c in ("open", "high", "low", "close", "volume")}


def fetch_ohlcv(conn: sqlite3.Connection, symbol: str, timeframe: str) -> pd.DataFrame:
    """All bars of one share and timeframe, oldest first.

    SQLite packs the rows into one JSON array, so Python fetches a single row instead of ~6,000. Python's sqlite3
    releases the GIL around every row it steps through; with many request threads busy, each of those releases had to
    wait for the GIL again, and reading one share's history took seconds instead of milliseconds."""
    raw = conn.execute(
        """SELECT json_group_array(json_array(datetime, open, high, low, close, volume, source)) FROM
           (SELECT datetime, open, high, low, close, volume, source FROM ohlcv WHERE symbol=? AND timeframe=? ORDER BY datetime)""",
        (symbol, timeframe),
    ).fetchone()[0]
    rows = json.loads(raw)
    if not rows:
        return pd.DataFrame(columns=OHLCV_COLUMNS)
    return pd.DataFrame(rows, columns=OHLCV_COLUMNS).astype(_PRICE_COLUMNS)


def list_tickers(conn: sqlite3.Connection, include_inactive: bool = False, tradable_only: bool = False) -> list[dict]:
    """Tickers with daily-bar count and last date. `tradable_only` drops indices, treasury bonds, debentures and
    corporate bonds (they are kept in the database for reference but are not analysed for signals)."""
    where = ["1=1"] if include_inactive else ["t.is_active=1"]
    if tradable_only:
        where.append("COALESCE(t.industry,'') NOT IN ('INDEX','GOVDBT','CB','DB')")
    rows = conn.execute(f"""SELECT t.symbol, t.name, t.sector, t.category, t.industry AS asset_type, t.is_active,
        COALESCE(s.n, 0) AS daily_bars, s.last_date
        FROM tickers t LEFT JOIN (SELECT symbol, COUNT(*) AS n, MAX(datetime) AS last_date FROM ohlcv
                                  WHERE timeframe='D' GROUP BY symbol) s ON s.symbol=t.symbol
        WHERE {' AND '.join(where)} ORDER BY t.symbol""").fetchall()  # nosec B608
    return [dict(r) for r in rows]


def bulk_upsert_daily(conn: sqlite3.Connection, rows: list[tuple], commit: bool = True) -> int:
    """Fast path for already-validated daily bars: (symbol, datetime, open, high, low, close, volume, value, trades, source).
    Idempotent: ON CONFLICT DO UPDATE (never REPLACE, which would cascade-delete indicator rows)."""
    conn.executemany(
        """INSERT INTO ohlcv (symbol, timeframe, datetime, open, high, low, close, volume, value, trades, source)
           VALUES (?,'D',?,?,?,?,?,?,?,?,?)
           ON CONFLICT(symbol, timeframe, datetime) DO UPDATE SET open=excluded.open, high=excluded.high,
             low=excluded.low, close=excluded.close, volume=excluded.volume,
             value=COALESCE(excluded.value, value), trades=COALESCE(excluded.trades, trades),
             source=excluded.source, fetched_at=datetime('now')""",
        rows,
    )
    if commit:
        conn.commit()
    return len(rows)


def upsert_ticker_meta(
    conn: sqlite3.Connection,
    symbol: str,
    sector: str | None = None,
    category: str | None = None,
    asset_type: str | None = None,
    name: str | None = None,
) -> None:
    """asset_type (EQ, MF, CB, DB, GOVDBT, INDEX) is kept in the `industry` column of the v1 schema."""
    conn.execute(
        """INSERT INTO tickers (symbol, name, sector, category, industry) VALUES (?,?,?,?,?)
           ON CONFLICT(symbol) DO UPDATE SET name=COALESCE(excluded.name, name), sector=COALESCE(excluded.sector, sector),
             category=COALESCE(excluded.category, category), industry=COALESCE(excluded.industry, industry),
             updated_at=datetime('now')""",
        (symbol, name, sector, category, asset_type),
    )


def last_daily_date(conn: sqlite3.Connection, real_only: bool = True) -> str | None:
    q = "SELECT MAX(datetime) FROM ohlcv WHERE timeframe='D'" + (" AND source NOT IN ('synthetic','derived')" if real_only else "")  # nosec B608
    return conn.execute(q).fetchone()[0]


def real_row_count(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM ohlcv WHERE timeframe='D' AND source NOT IN ('synthetic','derived')").fetchone()[0]


def get_sector(conn: sqlite3.Connection, symbol: str) -> str | None:
    row = conn.execute("SELECT sector FROM tickers WHERE symbol=?", (symbol,)).fetchone()
    return row[0] if row else None


def synthetic_row_count(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM ohlcv WHERE source='synthetic'").fetchone()[0]


def table_counts(conn: sqlite3.Connection) -> dict[str, int]:
    names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {n: conn.execute(f'SELECT COUNT(*) FROM "{n}"').fetchone()[0] for n in names}  # nosec B608


def log_audit(
    conn: sqlite3.Connection,
    event_type: str,
    entity: str | None = None,
    details: dict | None = None,
    actor: str = "system",
    commit: bool = True,
) -> None:
    conn.execute(
        "INSERT INTO audit_log (actor, event_type, entity, details_json) VALUES (?,?,?,?)",
        (actor, event_type, entity, json.dumps(details) if details else None),
    )
    if commit:
        conn.commit()


def recent_audit(conn: sqlite3.Connection, limit: int = 50) -> list[dict]:
    return [
        dict(r)
        for r in conn.execute("SELECT ts, actor, event_type, entity, details_json FROM audit_log ORDER BY id DESC LIMIT ?", (limit,))
    ]
