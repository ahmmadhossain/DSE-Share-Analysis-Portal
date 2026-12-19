"""The background signal scan stores results that reference the share's Weekly/Monthly bars. Another writer (the DSE
update, a price adjustment, the index update) deletes and rebuilds those bars, which once made a share fail with
"FOREIGN KEY constraint failed" and drop off the signal list (MAGURAPLEX, 2026-12-19)."""

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.services import analysis, dse_csv
from dse_core.config import get_config
from dse_core.db import get_connection, init_db

FIXTURE = Path(__file__).parent / "fixtures" / "dse_sample.csv"
CFG = get_config()


def fresh_file_db():
    path = os.path.join(tempfile.mkdtemp(), "race.db")
    c = get_connection(path)
    init_db(c)
    dse_csv.import_dse_csv(c, FIXTURE)
    analysis.clear_signal_cache()
    return path, c


class ScanRaceTests(unittest.TestCase):
    def test_no_other_writer_can_delete_the_bars_while_a_share_is_analysed(self):
        path, c = fresh_file_db()
        other = sqlite3.connect(path, timeout=0.2)
        other.execute("PRAGMA foreign_keys = ON")
        real = analysis.analyze_symbol
        blocked = []

        def analyse_while_another_writer_tries(*a, **k):
            try:  # what the DSE update does to a share whose prices changed
                other.execute("DELETE FROM ohlcv WHERE symbol='GP' AND source='derived'")
                other.commit()
            except sqlite3.OperationalError as exc:
                blocked.append(str(exc))
            return real(*a, **k)

        with mock.patch.object(analysis, "analyze_symbol", side_effect=analyse_while_another_writer_tries):
            analysis.run_analysis(c, "GP", None, 1e6, CFG, persist=True)
        self.assertEqual(len(blocked), 1)
        self.assertIn("locked", blocked[0])
        self.assertEqual(c.execute("SELECT COUNT(*) FROM final_signals WHERE symbol='GP'").fetchone()[0], 1)
        self.assertEqual(c.execute("PRAGMA foreign_key_check").fetchall(), [])
        other.execute("DELETE FROM ohlcv WHERE symbol='GP' AND source='derived'")  # free again once the share is done
        other.commit()
        other.close()
        c.close()

    def test_a_failed_store_never_drops_the_share_from_the_list(self):
        path, c = fresh_file_db()
        with mock.patch.object(analysis, "persist_signal", side_effect=sqlite3.IntegrityError("FOREIGN KEY constraint failed")):
            signals, skipped = analysis.scan(c, ["GP"], None, 1e6, CFG, persist=True)
        self.assertEqual([s["symbol"] for s in signals], ["GP"])
        self.assertEqual(skipped, [])
        self.assertFalse(c.in_transaction)  # the failed write was rolled back
        c.close()

    def test_a_store_that_fails_once_is_retried(self):
        path, c = fresh_file_db()
        real, calls = analysis.persist_signal, []

        def once(*a, **k):
            calls.append(1)
            if len(calls) == 1:
                raise sqlite3.IntegrityError("FOREIGN KEY constraint failed")
            return real(*a, **k)

        with mock.patch.object(analysis, "persist_signal", side_effect=once):
            signals, _ = analysis.scan(c, ["GP"], None, 1e6, CFG, persist=True)
        self.assertEqual(len(calls), 2)
        self.assertEqual([s["symbol"] for s in signals], ["GP"])
        self.assertEqual(c.execute("SELECT COUNT(*) FROM final_signals WHERE symbol='GP'").fetchone()[0], 1)
        c.close()
