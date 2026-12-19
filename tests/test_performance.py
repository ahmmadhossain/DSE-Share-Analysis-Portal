"""Behaviour that keeps the API fast under many visitors: read-only GETs, data-versioned caches, single-flight."""

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

from app.services import analysis, chart, dse_csv
from app.services.result_cache import ResultCache
from dse_core.config import get_config
from dse_core.db import get_connection, init_db

FIXTURE = Path(__file__).parent / "fixtures" / "dse_sample.csv"
CFG = get_config()


def fresh_file_db():
    path = os.path.join(tempfile.mkdtemp(), "perf.db")
    c = get_connection(path)
    init_db(c)
    dse_csv.import_dse_csv(c, FIXTURE)
    analysis.clear_signal_cache()
    return path, c


def total_changes(path):
    """Rows in the tables a request could write to."""
    c = get_connection(path)
    try:
        return {
            t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]  # nosec B608 - fixed names
            for t in ("ohlcv", "final_signals", "indicator_rsi", "signal_scans")
        }
    finally:
        c.close()


class ReadOnlyTests(unittest.TestCase):
    def test_read_only_connection_refuses_writes(self):
        path, c = fresh_file_db()
        c.close()
        ro = get_connection(path, read_only=True)
        with self.assertRaises(Exception):
            ro.execute("DELETE FROM ohlcv")
        ro.close()

    def test_analysis_chart_and_scan_write_nothing_without_persist(self):
        path, c = fresh_file_db()
        c.close()
        before = total_changes(path)
        ro = get_connection(path, read_only=True)  # would raise on any write
        r = analysis.run_analysis(ro, "GP", None, 1_000_000, CFG, persist=False)
        self.assertIn("W", r["results"])  # Weekly/Monthly built in memory, nothing stored
        chart.chart(ro, "GP", "W", 120, True, None, None, 20, 2.0, True, None, CFG)
        sigs, _ = analysis.scan(ro, None, None, 1_000_000, CFG)
        self.assertTrue(sigs)
        ro.close()
        self.assertEqual(total_changes(path), before)

    def test_in_memory_weekly_bars_match_the_stored_ones(self):
        path, c = fresh_file_db()
        mem = analysis.fetch_bars(c, "GP", "W")
        analysis.ensure_derived(c, "GP")
        stored = analysis.repo.fetch_ohlcv(c, "GP", "W")
        self.assertEqual(mem["datetime"].tolist(), stored["datetime"].tolist())
        self.assertEqual(mem["close"].round(4).tolist(), stored["close"].round(4).tolist())
        c.close()


class ScanCacheTests(unittest.TestCase):
    def test_one_scan_serves_every_capital_and_portfolio_setting(self):
        path, c = fresh_file_db()
        calls = []
        real = analysis.run_analysis

        def counting(*a, **k):
            calls.append(a[1])
            return real(*a, **k)

        analysis.run_analysis = counting
        try:
            analysis.portfolio_plan(c, {"capital": 100_000}, None, CFG)
            n = len(calls)
            self.assertGreater(n, 0)
            out = analysis.portfolio_plan(c, {"capital": 7_500_000, "max_holdings": 2, "max_position_pct": 10}, None, CFG)
            analysis.scan(c, None, None, 42.0, CFG)
            self.assertEqual(len(calls), n)  # no share analysed again
            self.assertEqual(out["capital"], 7_500_000)
        finally:
            analysis.run_analysis = real
        c.close()

    def test_new_data_invalidates_the_scan(self):
        path, c = fresh_file_db()
        first, _ = analysis.scan(c, None, None, 1e6, CFG)
        key1 = analysis.data_key(c)
        c.execute("INSERT INTO ingest_runs (kind, status) VALUES ('api', 'ok')")
        c.commit()
        self.assertNotEqual(analysis.data_key(c), key1)
        again, _ = analysis.scan(c, None, None, 1e6, CFG)
        self.assertEqual([s["symbol"] for s in first], [s["symbol"] for s in again])

    def test_stored_scan_is_shared_with_other_processes(self):
        path, c = fresh_file_db()
        stored, _ = analysis.scan(c, None, None, 1e6, CFG, persist=True)
        self.assertTrue(analysis.has_stored_scan(c, None, CFG))
        analysis.clear_signal_cache()  # as if another worker process, with empty memory, asks next
        real = analysis.run_analysis
        analysis.run_analysis = lambda *a, **k: self.fail("should be served from signal_scans")
        try:
            got, _ = analysis.scan(c, None, None, 1e6, CFG)
        finally:
            analysis.run_analysis = real
        self.assertEqual(got, stored)

    def test_callers_get_copies(self):
        path, c = fresh_file_db()
        sigs, _ = analysis.scan(c, None, None, 1e6, CFG)
        sigs[0]["action"] = "MUTATED"
        sigs.clear()
        again, _ = analysis.scan(c, None, None, 1e6, CFG)
        self.assertTrue(again)
        self.assertNotIn("MUTATED", {s["action"] for s in again})


class ResultCacheTests(unittest.TestCase):
    def test_single_flight(self):
        cache, calls = ResultCache(4), []

        def slow():
            calls.append(1)
            time.sleep(0.2)
            return "v"

        out = []
        threads = [threading.Thread(target=lambda: out.append(cache.get_or_compute("k", slow))) for _ in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(calls), 1)
        self.assertEqual(out, ["v"] * 20)

    def test_waiters_give_up_after_wait_timeout(self):
        from app.services.result_cache import CacheBusy

        cache, started = ResultCache(4), threading.Event()

        def slow():
            started.set()
            time.sleep(0.5)
            return "v"

        t = threading.Thread(target=lambda: cache.get_or_compute("k", slow))
        t.start()
        started.wait()
        with self.assertRaises(CacheBusy):
            cache.get_or_compute("k", slow, wait_timeout=0.05)
        t.join()
        self.assertEqual(cache.get_or_compute("k", slow, wait_timeout=0.05), "v")

    def test_lru_bound_and_errors_not_cached(self):
        cache = ResultCache(2)
        for k in "abc":
            cache.put(k, k)
        self.assertIsNone(cache.get("a"))
        self.assertEqual(cache.get("c"), "c")
        with self.assertRaises(ZeroDivisionError):
            cache.get_or_compute("x", lambda: 1 / 0)
        self.assertEqual(cache.get_or_compute("x", lambda: 5), 5)


if __name__ == "__main__":
    unittest.main()
