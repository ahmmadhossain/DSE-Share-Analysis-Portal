"""The cached ticker list, synthetic count, last date and data status: same answers as the uncached queries, served
from the cache while the data is unchanged, and rebuilt after every kind of write."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.services import data_summary, updater
from dse_core.db import get_connection, init_db
from dse_core.db import repository as repo


def bar(sym, day, close=10.0, source="dse"):
    return (sym, day, close, close, close, close, 1000, None, None, source)


class DataSummaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = get_connection(Path(self.tmp.name) / "t.db")
        init_db(self.conn)
        data_summary.clear()
        for sym, kind in (("GP", "EQ"), ("BRACBANK", "EQ"), ("00DSEX", "INDEX"), ("OLDCO", "EQ")):
            repo.upsert_ticker_meta(self.conn, sym, sector="X", asset_type=kind)
        self.conn.execute("UPDATE tickers SET is_active = CASE WHEN symbol='OLDCO' THEN 0 ELSE 1 END")
        repo.bulk_upsert_daily(self.conn, [bar(s, d) for s in ("GP", "BRACBANK", "00DSEX", "OLDCO") for d in ("2025-02-25", "2025-02-26")])

    def tearDown(self):
        self.conn.close()
        data_summary.clear()
        self.tmp.cleanup()

    def test_matches_the_uncached_queries_for_every_filter(self):
        for inactive in (False, True):
            for tradable in (False, True):
                self.assertEqual(
                    data_summary.list_tickers(self.conn, include_inactive=inactive, tradable_only=tradable),
                    repo.list_tickers(self.conn, include_inactive=inactive, tradable_only=tradable),
                )
        self.assertEqual(data_summary.synthetic_row_count(self.conn), repo.synthetic_row_count(self.conn))
        self.assertEqual(data_summary.last_daily_date(self.conn), repo.last_daily_date(self.conn))

    def test_unchanged_data_is_served_from_the_cache(self):
        data_summary.list_tickers(self.conn)
        with mock.patch.object(repo, "list_tickers", side_effect=AssertionError("scanned again")):
            data_summary.list_tickers(self.conn, tradable_only=True)
            data_summary.list_tickers(self.conn, include_inactive=True)

    def test_returned_rows_are_copies(self):
        data_summary.list_tickers(self.conn)[0]["daily_bars"] = -1
        self.assertNotEqual(data_summary.list_tickers(self.conn)[0]["daily_bars"], -1)

    def test_a_new_bar_is_seen(self):
        data_summary.list_tickers(self.conn)
        repo.bulk_upsert_daily(self.conn, [bar("GP", "2025-02-27")])
        gp = {t["symbol"]: t for t in data_summary.list_tickers(self.conn)}["GP"]
        self.assertEqual((gp["daily_bars"], gp["last_date"]), (3, "2025-02-27"))
        self.assertEqual(data_summary.last_daily_date(self.conn), "2025-02-27")

    def test_an_activity_change_is_seen(self):
        self.assertNotIn("OLDCO", {t["symbol"] for t in data_summary.list_tickers(self.conn)})
        self.conn.execute("UPDATE tickers SET is_active = 1 - is_active WHERE symbol IN ('OLDCO', 'GP')")  # count unchanged
        self.conn.commit()
        names = {t["symbol"] for t in data_summary.list_tickers(self.conn)}
        self.assertIn("OLDCO", names)
        self.assertNotIn("GP", names)

    def test_rows_rewritten_in_place_by_an_import_are_seen(self):
        repo.bulk_upsert_daily(self.conn, [bar("GP", "2025-02-27", source="synthetic")])
        self.assertEqual(data_summary.synthetic_row_count(self.conn), 1)
        run = self.conn.execute("INSERT INTO ingest_runs (kind) VALUES ('csv')").lastrowid
        repo.bulk_upsert_daily(self.conn, [bar("GP", "2025-02-27")])  # same key: an update, no new row
        self.conn.execute("UPDATE ingest_runs SET status='ok', finished_at=datetime('now') WHERE id=?", (run,))
        self.conn.commit()
        self.assertEqual(data_summary.synthetic_row_count(self.conn), 0)

    def test_data_status_keeps_the_live_parts_fresh(self):
        first = updater.data_status(self.conn)
        self.assertEqual((first["last_date"], first["active_symbols"]), ("2025-02-26", 3))
        with mock.patch.object(updater, "status", return_value={"running": True, "message": "x"}):
            self.assertTrue(updater.data_status(self.conn)["updater"]["running"])
        repo.bulk_upsert_daily(self.conn, [bar("GP", "2025-02-27")])
        self.assertEqual(updater.data_status(self.conn)["last_date"], "2025-02-27")


if __name__ == "__main__":
    unittest.main()
