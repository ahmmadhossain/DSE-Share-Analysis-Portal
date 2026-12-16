from __future__ import annotations

import sqlite3
from importlib import resources
from pathlib import Path

SCHEMA_VERSION = 8
SCHEMA_HISTORY = [
    (2, "v2: + price_adjustments (DSE corporate actions)"),
    (3, "v3: + saved_screens (screener)"),
    (4, "v4: + watchlist, trades (portfolio tracker)"),
    (5, "v5: + company_news, company_profile, company_financials, company_dividends (DSE company pages)"),
    (6, "v6: + fund_manager_runs, fund_manager_picks (AI fund manager)"),
    (7, "v7: + rank_models, rank_backtests, rank_backtest_daily, top10_predictions, top10_outcomes, rank_jobs (Top 10 ranking)"),
    (8, "v8: + fund_manager_runs.data_key, top10_as_of, models_used (AI report reused until new data arrives)"),
]

# Columns added to existing tables after their first version: CREATE TABLE IF NOT EXISTS does not add them to an
# existing database, so init_db adds the missing ones (idempotent, data kept).
ADDED_COLUMNS = {
    "fund_manager_runs": [("data_key", "TEXT"), ("top10_as_of", "TEXT"), ("models_used", "TEXT")],
}


def get_connection(path: str | Path) -> sqlite3.Connection:
    """Open SQLite with the pragmas the project relies on (FKs are OFF by default in SQLite)."""
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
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
