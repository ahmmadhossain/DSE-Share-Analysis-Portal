"""Bring the SQLite store up to date with the DSE website (www.dse.com.bd day-end archive).

    python scripts/update_dse_data.py                 # from the last stored day up to today (Asia/Dhaka)
    python scripts/update_dse_data.py --end 2026-12-31
    python scripts/update_dse_data.py --status        # just show how current the data is

Safe to run as often as you like (idempotent upserts). Logs go to the console and to logs/dse_update.log.
Schedule it daily after the 14:30 close with scripts/register_windows_task.ps1 (Windows) or cron (Linux/macOS):
    30 16 * * 0-4  cd /path/to/dse-portal && python scripts/update_dse_data.py"""

import argparse
import json
import logging
import os
import sys
from datetime import date
from logging.handlers import RotatingFileHandler

import _bootstrap  # noqa: F401

from app.services import updater
from app.services.dse_archive import DSEArchiveClient
from dse_core.db import get_connection, init_db


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=os.getenv("DB_PATH", str(_bootstrap.ROOT / "data" / "dse.db")))
    ap.add_argument("--end", type=date.fromisoformat, help="last date to fetch (default: today)")
    ap.add_argument("--start", type=date.fromisoformat, help="first date to fetch (default: a few days before the last stored date)")
    ap.add_argument("--base-url", default=os.getenv("DSE_BASE_URL", "https://www.dse.com.bd"))
    ap.add_argument("--status", action="store_true", help="print data status and exit")
    a = ap.parse_args()

    log_dir = _bootstrap.ROOT / "logs"
    log_dir.mkdir(exist_ok=True)
    handlers = [
        logging.StreamHandler(),
        RotatingFileHandler(log_dir / "dse_update.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8"),
    ]
    logging.basicConfig(level="INFO", format="%(asctime)s %(levelname)s %(name)s %(message)s", handlers=handlers)

    conn = get_connection(a.db)
    try:
        init_db(conn)
        if a.status:
            print(json.dumps(updater.data_status(conn), indent=2, default=str))
            return 0
        res = updater.update_to_date(
            conn,
            DSEArchiveClient(a.base_url),
            end=a.end,
            start=a.start,
            actor="cli",
            progress=lambda m: logging.getLogger("update").info(m),
        )
        print(json.dumps(res, indent=2, default=str))
        return 0 if res.get("status") == "ok" else 1
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
