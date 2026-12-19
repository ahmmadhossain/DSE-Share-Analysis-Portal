from __future__ import annotations

import os
import sqlite3
from importlib import resources
from pathlib import Path

SCHEMA_VERSION = 9
SCHEMA_HISTORY = [
    (2, "v2: + price_adjustments (DSE corporate actions)"),
    (3, "v3: + saved_screens (screener)"),
    (4, "v4: + watchlist, trades (portfolio tracker)"),
    (5, "v5: + company_news, company_profile, company_financials, company_dividends (DSE company pages)"),
    (6, "v6: + fund_manager_runs, fund_manager_picks (AI fund manager)"),
    (7, "v7: + rank_models, rank_backtests, rank_backtest_daily, top10_predictions, top10_outcomes, rank_jobs (Top 10 ranking)"),
    (8, "v8: + fund_manager_runs.data_key, top10_as_of, models_used (AI report reused until new data arrives)"),
    (9, "v9: + signal_scans (precomputed full-market signals shared by the API workers)"),
]

# Columns added to existing tables after their first version: CREATE TABLE IF NOT EXISTS does not add them to an
# existing database, so init_db adds the missing ones (idempotent, data kept).
ADDED_COLUMNS = {
    "fund_manager_runs": [("data_key", "TEXT"), ("top10_as_of", "TEXT"), ("models_used", "TEXT")],
}


# Memory-mapped reads (bytes; 0 = off, the default). Mapping and unmapping on every short-lived connection costs more
# than it saves when many threads open connections at once, so it is only worth it for long-lived connections.
MMAP_BYTES = int(os.getenv("SQLITE_MMAP_BYTES", "0"))
BUSY_TIMEOUT_MS = 30_000  # a writer waits up to 30 s for another writer instead of failing with "database is locked"


def get_connection(path: str | Path, read_only: bool = False) -> sqlite3.Connection:
    """Open SQLite with the pragmas the project relies on (FKs are OFF by default in SQLite).

    WAL lets any number of readers run alongside the one writer. `read_only` (every GET request) adds
    PRAGMA query_only, so a request handler that tried to write would fail loudly instead of queueing for the write lock.
    """
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=BUSY_TIMEOUT_MS / 1000, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA temp_store = MEMORY")
    conn.execute(f"PRAGMA mmap_size = {MMAP_BYTES}")
    if read_only:
        conn.execute("PRAGMA query_only = ON")
    return conn


def init_db(conn: sqlite3.Connection) -> int:
    """Apply schema.sql (idempotent) and record the version."""
    conn.executescript(resources.files("dse_core.db").joinpath("schema.sql").read_text(encoding="utf-8"))
    conn.execute("DROP INDEX IF EXISTS ix_ohlcv_lookup")  # v1 duplicate of the UNIQUE index (~20% of the DB size)
    conn.execute("CREATE INDEX IF NOT EXISTS ix_ohlcv_tf_date ON ohlcv (timeframe, datetime)")
    for table, cols in ADDED_COLUMNS.items():
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}  # nosec B608 - fixed table names
        for name, typ in cols:
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {typ}")  # nosec B608 - fixed names
    conn.executemany("INSERT OR IGNORE INTO schema_version (version, description) VALUES (?, ?)", SCHEMA_HISTORY)
    conn.commit()
    return conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
