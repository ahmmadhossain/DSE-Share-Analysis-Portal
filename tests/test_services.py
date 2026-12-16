"""Service-layer tests: real SQLite, real engine, no web framework needed."""

import json
import unittest
from pathlib import Path

from app.services import analysis, dse_csv, ingestion
from dse_core.config import get_config
from dse_core.db import get_connection, init_db
from dse_core.db import repository as repo

CFG = get_config()


FIXTURE = Path(__file__).parent / "fixtures" / "dse_sample.csv"  # 900 real DSE days for 4 shares


def fresh():
    c = get_connection(":memory:")
    init_db(c)
    dse_csv.import_dse_csv(c, FIXTURE)
    analysis.clear_signal_cache()
    return c


class IngestionTests(unittest.TestCase):
    def test_real_data_load(self):
        c = fresh()
        self.assertEqual({t["symbol"] for t in repo.list_tickers(c)}, {"GP", "SQURPHARMA", "BRACBANK", "AMCL(PRAN)"})
        self.assertEqual(repo.synthetic_row_count(c), 0)
        self.assertEqual(repo.get_sector(c, "GP"), "Telecommunication")

    def test_csv_import_valid_and_rejected_rows(self):
        c = get_connection(":memory:")
        init_db(c)
        csv = (
            "Symbol,Date,Open,High,Low,Close,Volume,Sector\n"
            "abc,2025-01-05,10,11,9.5,10.5,1000,Bank\n"
            "ABC,2025-01-06,10,9,9.5,10.5,1000,Bank\n"  # high < low -> rejected by validation
            "ABC,not-a-date,10,11,9,10,100,Bank\n"  # unparsable date
            "ABC,2025-01-07,10,11,9,10,100,Bank\n"
        )
        out = ingestion.import_csv(c, csv)
        self.assertEqual((out["rows_written"], out["rows_rejected"], out["symbols"]), (2, 2, 1))
        self.assertEqual(repo.get_sector(c, "ABC"), "Bank")

    def test_csv_missing_columns(self):
        c = get_connection(":memory:")
        init_db(c)
        with self.assertRaises(ValueError):
            ingestion.import_csv(c, "symbol,date,close\nA,2025-01-01,5\n")


class AnalysisTests(unittest.TestCase):
    def test_analysis_persists_all_computed_tables(self):
        c = fresh()
        r = analysis.run_analysis(c, "GP", None, 1_000_000, CFG)
        counts = repo.table_counts(c)
        for t in (
            "indicator_rsi",
            "indicator_macd",
            "indicator_money_flow",
            "indicator_volume",
            "market_structure",
            "fibonacci_levels",
            "trading_model_signals",
            "modern_model_outputs",
            "final_signals",
        ):
            self.assertGreater(counts[t], 0, t)
        row = c.execute("SELECT action, confidence, ai_p_success FROM final_signals WHERE symbol='GP'").fetchone()
        self.assertEqual(row["action"], r["action"])
        self.assertIsNone(row["ai_p_success"])

    def test_rerun_is_idempotent(self):
        c = fresh()
        analysis.run_analysis(c, "GP", None, 1_000_000, CFG)
        before = repo.table_counts(c)
        analysis.run_analysis(c, "GP", None, 1_000_000, CFG)
        self.assertEqual(before, repo.table_counts(c))

    def test_response_is_json_serialisable_and_shaped(self):
        c = fresh()
        resp = analysis.to_response("GP", analysis.run_analysis(c, "GP", None, 1_000_000, CFG), "D", 120)
        json.dumps(resp)  # must not raise (no NaN objects / numpy types)
        self.assertEqual(len(resp["chart"]["candles"]["close"]), 120)
        self.assertEqual(len(resp["chart"]["indicators"]["rsi"]), 120)
        self.assertEqual(set(resp["per_timeframe"]), {"M", "W", "D"})
        self.assertIn("stop_loss", resp["plan"])

    def test_unknown_symbol_and_short_history(self):
        c = fresh()
        with self.assertRaises(analysis.UnknownSymbol):
            analysis.run_analysis(c, "NOPE", None, 1e6, CFG)
        repo.upsert_ticker(c, "TINY")
        with self.assertRaises(ValueError):
            analysis.run_analysis(c, "TINY", None, 1e6, CFG)

    def test_scan_skips_bad_symbols_and_plan_respects_limits(self):
        c = fresh()
        repo.upsert_ticker(c, "TINY")
        out = analysis.portfolio_plan(c, {"capital": 1_000_000, "max_holdings": 3, "save": True, "portfolio_name": "t"}, None, CFG)
        self.assertEqual(out["skipped"][0]["symbol"], "TINY")
        self.assertLessEqual(len(out["allocations"]), 3)
        self.assertEqual(len(analysis.saved_portfolio(c, "t")), len(out["allocations"]))
        self.assertLessEqual(out["risk_summary"]["invested_pct"], 100)


if __name__ == "__main__":
    unittest.main()


class StockChartBDTests(unittest.TestCase):
    """Payload shapes below are ASSUMED (real format unverified); they test tolerance and failure messages."""

    def test_parse_variants_and_sorting(self):
        from app.services.stockchartbd import parse_history

        a = {
            "data": [
                {"date": "2025-01-06", "open": "10", "high": "11", "low": "9", "close": "10.5", "volume": "1,200"},
                {"date": "2025-01-05", "open": 9, "high": 10, "low": 8.5, "close": 9.5, "volume": 900},
            ]
        }
        bars = parse_history("GP", a)
        self.assertEqual([b.datetime for b in bars], ["2025-01-05", "2025-01-06"])
        self.assertEqual(bars[1].volume, 1200.0)
        b = [{"Date": "2025-01-05", "O": 1, "H": 2, "L": 1, "C": 2, "Vol": 5}]
        self.assertEqual(parse_history("GP", b)[0].close, 2.0)

    def test_parse_failures_are_descriptive(self):
        from app.services.stockchartbd import SourceError, parse_history

        with self.assertRaises(SourceError) as e:
            parse_history("GP", {"data": [{"date": "2025-01-05", "close": 1}]})
        self.assertIn("keys seen", str(e.exception))
        with self.assertRaises(SourceError):
            parse_history("GP", {"error": "unknown symbol"})
        with self.assertRaises(SourceError):
            parse_history("GP", {"foo": 1})

    def test_rate_budget(self):
        from app.services.stockchartbd import RateBudget, RateLimited

        b = RateBudget(2)
        b.take()
        b.take()
        with self.assertRaises(RateLimited):
            b.take()

    def test_sync_isolates_failures_and_stops_on_rate_limit(self):
        from app.services.stockchartbd import RateLimited, SourceError
        from dse_core.db.validation import Bar

        class Fake:
            def fetch_history(self, sym, limit):
                if sym == "BAD":
                    raise SourceError("boom")
                if sym == "LIMIT":
                    raise RateLimited("slow down")
                return [Bar(sym, "D", "2025-01-05", 10, 11, 9, 10, 100, "stockchartbd")]

        c = get_connection(":memory:")
        init_db(c)
        out = ingestion.sync_symbols(c, Fake(), ["GP", "BAD", "LIMIT", "NEVER"])
        self.assertEqual([r["status"] for r in out["results"]], ["ok", "error", "rate_limited"])
        self.assertEqual(out["rows_written"], 1)
        self.assertEqual(repo.get_sector(c, "GP"), None)
        self.assertEqual(c.execute("SELECT COUNT(*) FROM ohlcv WHERE source='stockchartbd'").fetchone()[0], 1)
