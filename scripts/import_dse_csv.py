"""Bulk-import the historical DSE file into SQLite (removes synthetic demo data first).

    python scripts/import_dse_csv.py --csv ../dse_data.csv --db data/dse.db

Idempotent: running it again only rewrites the same rows."""

import argparse
import json
import logging
import os

import _bootstrap  # noqa: F401

from app.services.dse_csv import import_dse_csv
from dse_core.db import get_connection, init_db


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--csv", default=os.getenv("DSE_CSV_PATH", str(_bootstrap.ROOT.parent / "dse_data.csv")))
    ap.add_argument("--db", default=os.getenv("DB_PATH", str(_bootstrap.ROOT / "data" / "dse.db")))
    a = ap.parse_args()
    logging.basicConfig(level="INFO", format="%(asctime)s %(levelname)s %(message)s")
    conn = get_connection(a.db)
    try:
        init_db(conn)
        print(json.dumps(import_dse_csv(conn, a.csv), indent=2))
    finally:
        conn.close()


if __name__ == "__main__":
    main()
