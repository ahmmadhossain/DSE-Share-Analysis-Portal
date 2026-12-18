"""Real-data pipeline: dse_data.csv cleaning, DSE archive parsing, and the incremental updater."""

import unittest
from datetime import date
from pathlib import Path

import pandas as pd

from app.services import dse_csv, updater
from app.services.dse_archive import (
    DayEndRow,
    DSEArchiveClient,
    MarketSummaryRow,
    SourceError,
    month_windows,
    parse_day_end,
    parse_market_summary,
    parse_snapshot,
)
from dse_core.db import get_connection, init_db
from dse_core.db import repository as repo
from dse_core.db.validation import Bar

FIXTURE = Path(__file__).parent / "fixtures" / "dse_sample.csv"

# Shape copied from https://www.dse.com.bd/api/live/data-archive/day-end on 2026-12-09 (GP, 20-26 Feb 2025).
DAY_END_GP = {
    "rows": [
        {
            "serial": 1,
            "date": "2025-02-26",
            "tradingCode": "GP",
            "ltp": 0,
            "high": 0,
            "low": 0,
            "openp": 0,
            "closep": 344.1,
            "ycp": 344.1,
            "trade": 0,
            "value": 0,
            "volume": 0,
        },
        {
            "serial": 2,
            "date": "2025-02-25",
            "tradingCode": "GP",
            "ltp": 344.1,
            "high": 345.1,
            "low": 342,
            "openp": 345,
            "closep": 344.1,
            "ycp": 344.9,
            "trade": 900,
            "value": 213.5,
            "volume": 620471,
        },
        {
            "serial": 3,
            "date": "2025-02-24",
            "tradingCode": "GP",
            "ltp": 344.9,
            "high": 347,
            "low": 344.5,
            "openp": 346,
            "closep": 344.9,
            "ycp": 346.4,
            "trade": 400,
            "value": 76.1,
            "volume": 220604,
        },
    ],
    "page": 1,
    "pageSize": 500,
    "total": 3,
}


def db():
    c = get_connection(":memory:")
    init_db(c)
    return c


def row(sym, d, c, ycp=None, v=1000):
    return DayEndRow(sym, d, c, c * 1.01, c * 0.99, c, v, 1.0, 10, ycp)


class FakeClient:
    def __init__(self, rows, meta=None, summary=None):
        self.rows, self.meta, self.calls, self.summary, self.summary_calls = rows, meta or {}, [], summary or [], []

    def market_summary(self, start, end, progress=None):
        self.summary_calls.append((start, end))
        return [m for m in self.summary if start.isoformat() <= m.date <= end.isoformat()]

    def instrument_meta(self):
        return self.meta

    def day_end(self, start, end, instrument=None, progress=None):
        self.calls.append((start, end))
        return [r for r in self.rows if start.isoformat() <= r.date <= end.isoformat()], 0


class CsvCleaningTests(unittest.TestCase):
    def test_quirks_are_handled(self):
        raw = pd.DataFrame(
            {
                "Date": ["2025-01-05", "2025-01-05", "2025-01-06", "2025-01-06", "bad", "2025-01-07", "2025-01-07"],
                "Scrip": ["AMCL(PRAN)", "contins", "AMCL(PRAN)", "00DSEX", "GP", "GP", "XYZ"],
                "Open": [12.6745391874985, -0.18, 10, 5000, 1, 300, 5],
                "High": [12.0, 0.27, 11, 5010, 1, 301, 5],  # first row: high below open -> repaired
                "Low": [11.5, -0.36, 9, 4990, 1, 299, 5],
                "Close": [11.9, 0.18, 10.5, 5005, 1, 300, 5],
                "Volume": [100, 5, 0, 0, 1, 10, 0],
            }
        )
        df, rep = dse_csv.clean_frame(raw)
        self.assertEqual(rep["dropped_unparsable"], 1)
        self.assertEqual(rep["dropped_non_positive"], 1)
        self.assertEqual(rep["dropped_zero_volume"], 2)  # shares only; the index row is kept
        self.assertEqual(rep["repaired_high_low"], 1)
        self.assertEqual(set(df["symbol"]), {"AMCL(PRAN)", "00DSEX", "GP"})
        first = df[df["symbol"] == "AMCL(PRAN)"].iloc[0]
        self.assertEqual(first["open"], 12.6745)
        self.assertEqual(first["high"], 12.6745)

    def test_missing_columns(self):
        with self.assertRaises(ValueError):
            dse_csv.clean_frame(pd.DataFrame({"Date": [], "Close": []}))

    def test_fixture_import_is_idempotent_and_tags_instruments(self):
        c = db()
        a = dse_csv.import_dse_csv(c, FIXTURE)
        n = repo.real_row_count(c)
        b = dse_csv.import_dse_csv(c, FIXTURE)
        self.assertEqual(a["rows_out"], b["rows_out"])
        self.assertEqual(n, repo.real_row_count(c))
        self.assertEqual(repo.last_daily_date(c), "2025-02-26")
        self.assertEqual(
            c.execute("SELECT sector, industry FROM tickers WHERE symbol='SQURPHARMA'").fetchone()[:], ("Pharmaceuticals & Chemicals", "EQ")
        )

    def test_demo_rows_are_purged(self):
        c = db()
        repo.upsert_ticker(c, "DEMOBANK", "Demo Bank Ltd (synthetic)", "Bank")
        repo.upsert_ohlcv(c, [Bar("DEMOBANK", "D", "2024-01-01", 10, 11, 9, 10, 100, "synthetic")])
        dse_csv.import_dse_csv(c, FIXTURE)
        self.assertEqual(repo.synthetic_row_count(c), 0)
        self.assertIsNone(c.execute("SELECT 1 FROM tickers WHERE symbol='DEMOBANK'").fetchone())


class ArchiveParsingTests(unittest.TestCase):
    def test_day_end_skips_no_trade_rows(self):
        rows, skipped, page, total = parse_day_end(DAY_END_GP)
        self.assertEqual((len(rows), skipped, page, total), (2, 1, 1, 3))
        r = rows[0]
        self.assertEqual(
            (r.symbol, r.date, r.open, r.high, r.low, r.close, r.volume, r.ycp), ("GP", "2025-02-25", 345, 345.1, 342, 344.1, 620471, 344.9)
        )

    def test_bad_shapes(self):
        with self.assertRaises(SourceError):
            parse_day_end({"data": []})
        with self.assertRaises(SourceError):
            parse_snapshot({"prices": {"cols": ["code"], "rows": []}})

    def test_snapshot_meta(self):
        meta = parse_snapshot(
            {
                "prices": {
                    "cols": ["code", "ltp", "category", "board", "sector", "assetType"],
                    "rows": [["GP", 1, "A", "PUBLIC", "Telecom", "EQ"]],
                }
            }
        )
        self.assertEqual(meta["GP"], {"sector": "Telecommunication", "category": "A", "board": "PUBLIC", "asset_type": "EQ"})

    def test_market_summary_is_parsed_and_windowed(self):
        # Shape copied from https://www.dse.com.bd/api/live/data-archive/market-summary on 2026-12-18 (newest first, no paging).
        payload = {
            "rows": [
                {"date": "2025-03-04", "dsex": 5194.10631, "dsexChange": -26.55875, "ds30": 1889.5751, "ds30Change": -8.9439,
                 "totalTrade": 119714, "totalValue": 3385.639, "totalVolume": 134910616, "marketCap": 6866455.618233},
                {"date": "2025-03-03", "dsex": 5220.66506, "dsexChange": -16.18229, "ds30": 1898.519, "ds30Change": -5.16053,
                 "totalTrade": 129594, "totalValue": 3817.491, "totalVolume": 140724269, "marketCap": 6883599.883805},
            ]
        }  # fmt: skip
        rows = parse_market_summary(payload)
        self.assertEqual([m.date for m in rows], ["2025-03-03", "2025-03-04"])  # oldest first
        self.assertEqual(rows[0], MarketSummaryRow("2025-03-03", 5220.66506, -16.18229, 1898.519, -5.16053, 129594, 3817.491))
        with self.assertRaises(SourceError):
            parse_market_summary({"data": []})

        client, asked = DSEArchiveClient(), []

        def fake_get(path, params):
            asked.append((path, params))
            stray = {"date": "2024-12-18", "dsex": 5200.0}  # what the endpoint returns for a range it has nothing for
            return {"rows": payload["rows"] + [stray]}

        client._get_json = fake_get
        got = client.market_summary(date(2025, 1, 1), date(2025, 12, 31))
        self.assertEqual([m.date for m in got], ["2025-03-03", "2025-03-04"])  # each day once, the stray row dropped
        self.assertEqual(asked[0], ("/api/live/data-archive/market-summary", {"from": "2025-01-01", "to": "2025-10-27"}))
        self.assertEqual(len(asked), 2)  # windows stay under the endpoint's 400-row cap

    def test_month_windows_cover_range(self):
        w = list(month_windows(date(2025, 2, 27), date(2025, 5, 3)))
        self.assertEqual(w[0][0], date(2025, 2, 27))
        self.assertEqual(w[-1][1], date(2025, 5, 3))
        self.assertTrue(all((b - a).days <= 30 for a, b in w))


class UpdaterTests(unittest.TestCase):
    def setUp(self):
        self._min = updater.FULL_MARKET_MIN_CODES
        updater.FULL_MARKET_MIN_CODES = 1  # the fixture has 4 codes, not a full market
        self.addCleanup(setattr, updater, "FULL_MARKET_MIN_CODES", self._min)
        self.c = db()
        dse_csv.import_dse_csv(self.c, FIXTURE)  # GP last close 2025-02-25: 344.1 (no 02-26 trade)
        self.gp_before = self.c.execute("SELECT close FROM ohlcv WHERE symbol='GP' AND datetime='2025-02-25'").fetchone()[0]

    def test_appends_new_days_and_reruns_are_idempotent(self):
        rows = [row("GP", "2025-03-02", 330.0, ycp=344.1), row("GP", "2025-03-03", 332.0, ycp=330.0), row("NEWCO", "2025-03-03", 10.0)]
        client = FakeClient(rows, {"GP": {"sector": "Telecommunication", "category": "A", "asset_type": "EQ"}})
        r1 = updater.update_to_date(self.c, client, end=date(2025, 3, 3))
        self.assertEqual(r1["status"], "ok")
        self.assertEqual(r1["last_date"], "2025-03-03")
        self.assertEqual(r1["adjustments"], [])
        self.assertEqual(client.calls[0][0], date(2025, 2, 21))  # overlaps the last stored days
        n = repo.real_row_count(self.c)
        r2 = updater.update_to_date(self.c, client, end=date(2025, 3, 3))
        self.assertEqual(r2["status"], "ok")
        self.assertEqual(n, repo.real_row_count(self.c))
        self.assertEqual(self.c.execute("SELECT source FROM ohlcv WHERE symbol='GP' AND datetime='2025-03-03'").fetchone()[0], "dse")
        self.assertIsNotNone(self.c.execute("SELECT 1 FROM tickers WHERE symbol='NEWCO'").fetchone())

    def test_hole_between_csv_and_recent_days_is_detected(self):
        recent = [row("GP", "2026-12-08", 300.0, ycp=344.1), row("GP", "2026-12-09", 301.0, ycp=300.0)]
        updater.store_rows(self.c, recent, adjust=False)  # like a v1 database that only fetched recent days
        self.assertEqual(updater.coverage_start(self.c), date(2025, 2, 21))
        self.assertGreater(updater.data_status(self.c)["days_behind"], 600)
        client = FakeClient([row("GP", "2025-03-02", 330.0, ycp=344.1)])
        updater.update_to_date(self.c, client, end=date(2026, 12, 9))
        self.assertEqual(client.calls[0][0], date(2025, 2, 21))

    def test_v1_database_with_other_sources_still_imports_csv(self):
        c = db()
        updater.store_rows(c, [row("GP", "2026-12-09", 300.0)], adjust=False)
        self.assertFalse(dse_csv.has_real_data(c))
        dse_csv.import_dse_csv(c, FIXTURE)
        self.assertTrue(dse_csv.has_real_data(c))

    def test_bonus_issue_back_adjusts_history_once(self):
        # 20% stock dividend: DSE resets ycp to 344.1 / 1.2 = 286.75 on the ex-date.
        rows = [
            row("GP", "2025-02-25", 344.1, ycp=344.9),  # raw overlap day, refetched on every run
            row("GP", "2025-03-02", 290.0, ycp=286.75),
            row("GP", "2025-03-03", 291.0, ycp=290.0),
        ]
        client = FakeClient(rows)
        r = updater.update_to_date(self.c, client, end=date(2025, 3, 3))
        self.assertEqual(len(r["adjustments"]), 1)
        self.assertAlmostEqual(r["adjustments"][0]["ratio"], 1 / 1.2, places=3)
        after = self.c.execute("SELECT close FROM ohlcv WHERE symbol='GP' AND datetime='2025-02-25'").fetchone()[0]
        self.assertAlmostEqual(after, self.gp_before / 1.2, places=2)
        updater.update_to_date(self.c, client, end=date(2025, 3, 3), start=date(2025, 2, 20))  # re-run over the ex-date
        again = self.c.execute("SELECT close FROM ohlcv WHERE symbol='GP' AND datetime='2025-02-25'").fetchone()[0]
        self.assertAlmostEqual(again, after, places=4)
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM price_adjustments").fetchone()[0], 1)
        self.assertEqual(self.c.execute("SELECT close FROM ohlcv WHERE symbol='GP' AND datetime='2025-03-02'").fetchone()[0], 290.0)

    def test_reimport_keeps_corporate_action_adjustment(self):
        rows = [row("GP", "2025-02-25", 344.1, ycp=344.9), row("GP", "2025-03-02", 290.0, ycp=286.75)]
        updater.update_to_date(self.c, FakeClient(rows), end=date(2025, 3, 2))
        q = "SELECT close FROM ohlcv WHERE symbol='GP' AND datetime=?"
        adjusted = self.c.execute(q, ("2025-02-24",)).fetchone()[0]
        dse_csv.import_dse_csv(self.c, FIXTURE)  # raw (unadjusted) file uploaded again
        self.assertAlmostEqual(self.c.execute(q, ("2025-02-24",)).fetchone()[0], adjusted, places=3)
        self.assertEqual(self.c.execute(q, ("2025-03-02",)).fetchone()[0], 290.0)  # after the ex-date: untouched

    def test_reimport_drops_stale_weekly_monthly(self):
        from app.services.analysis import ensure_derived

        ensure_derived(self.c, "GP")
        n = "SELECT COUNT(*) FROM ohlcv WHERE symbol='GP' AND source='derived'"
        self.assertGreater(self.c.execute(n).fetchone()[0], 0)
        dse_csv.import_dse_csv(self.c, FIXTURE)
        self.assertEqual(self.c.execute(n).fetchone()[0], 0)  # rebuilt from the new Daily bars on next analysis

    def test_up_to_date_and_failure_paths(self):
        class Boom(FakeClient):
            def day_end(self, *a, **k):
                raise SourceError("HTTP 503")

        self.assertEqual(updater.update_to_date(self.c, FakeClient([]), end=date(2025, 2, 20))["message"], "already up to date")
        r = updater.update_to_date(self.c, Boom([]), end=date(2025, 3, 3))
        self.assertEqual(r["status"], "failed")
        self.assertEqual(self.c.execute("SELECT status FROM ingest_runs ORDER BY id DESC LIMIT 1").fetchone()[0], "failed")
        self.assertFalse(updater.status()["running"])

    def test_dsex_ds30_are_merged_into_the_csv_history(self):
        csv_bar = ("2025-02-26", 5267.88572, 5286.48606, 5253.78918, 5253.78918, 4633907000)
        for sym in ("00DSEX", "00DS30"):  # what dse_data.csv holds for the indices
            self.c.execute(
                "INSERT INTO tickers (symbol, name, sector, industry) VALUES (?, ?, 'Index', 'INDEX')", (sym, f"{sym[2:]} index")
            )
            self.c.execute(
                "INSERT INTO ohlcv (symbol, timeframe, datetime, open, high, low, close, volume, source) VALUES (?,'D',?,?,?,?,?,?,'dse_csv')",
                (sym, *csv_bar),
            )
        summary = [
            MarketSummaryRow("2025-02-26", 9999.0, 1.0, 9999.0, 1.0, 1, 1.0),  # overlap day: the file's row must win
            MarketSummaryRow("2025-03-02", 5237.0, -16.79, 1903.7, -5.2, 120000, 3500.5),
            MarketSummaryRow("2025-03-03", 5220.66506, -16.18229, 1898.519, -5.16053, 129594, 3817.491),
        ]
        client = FakeClient([row("GP", "2025-03-03", 332.0, ycp=344.1)], summary=summary)
        r = updater.update_to_date(self.c, client, end=date(2025, 3, 3))
        self.assertEqual(r["status"], "ok")
        self.assertEqual(client.summary_calls[0][0], date(2025, 2, 21))  # same run as the shares, from the indices' last day
        self.assertEqual((r["index_rows_added"], r["index_rows_updated"], r["index_last_date"]), (4, 0, "2025-03-03"))
        q = "SELECT open, high, low, close, volume, source FROM ohlcv WHERE symbol=? AND timeframe='D' AND datetime=?"
        self.assertEqual(self.c.execute(q, ("00DSEX", "2025-02-26")).fetchone()[3:], (5253.78918, 4633907000, "dse_csv"))
        o, h, lo, c, v, src = self.c.execute(q, ("00DSEX", "2025-03-03")).fetchone()
        self.assertAlmostEqual(o, 5220.66506 + 16.18229, places=4)  # open = previous close, as in dse_data.csv
        self.assertEqual((h, lo, c, v, src), (o, 5220.66506, 5220.66506, 3817491000, "dse_index"))
        self.assertEqual(self.c.execute(q, ("00DS30", "2025-03-02")).fetchone()[3], 1903.7)
        # a re-run refreshes the updater's own rows and adds nothing twice
        summary[2] = MarketSummaryRow("2025-03-03", 5221.0, -15.0, 1898.6, -5.0, 129594, 3817.491)
        r2 = updater.update_to_date(self.c, client, end=date(2025, 3, 3))
        self.assertEqual((r2["index_rows_added"], r2["index_rows_updated"]), (0, 4))
        self.assertEqual(self.c.execute(q, ("00DSEX", "2025-03-03")).fetchone()[3], 5221.0)
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM ohlcv WHERE symbol='00DSEX' AND timeframe='D'").fetchone()[0], 3)

    def test_indices_are_fetched_even_when_shares_are_current_and_their_failure_is_not_fatal(self):
        class NoSummary(FakeClient):
            def market_summary(self, *a, **k):
                raise SourceError("HTTP 503")

        r = updater.update_to_date(self.c, NoSummary([row("GP", "2025-03-03", 332.0, ycp=344.1)]), end=date(2025, 3, 3))
        self.assertEqual(r["status"], "ok")
        self.assertEqual(r["index_error"], "HTTP 503")
        self.assertIsNotNone(self.c.execute("SELECT 1 FROM ohlcv WHERE symbol='GP' AND datetime='2025-03-03'").fetchone())
        # no index stored yet: the first fetch starts where DSE's market-summary archive begins
        client = FakeClient([], summary=[MarketSummaryRow("2025-02-20", 5300.0, 2.0, 1950.0, 1.0, 1, 1.0)])
        r = updater.update_to_date(self.c, client, end=date(2025, 2, 20))
        self.assertEqual(r["message"], "already up to date")
        self.assertEqual(client.summary_calls[0][0], updater.INDEX_HISTORY_START)
        self.assertEqual(r["index_rows_added"], 2)
        self.assertEqual(self.c.execute("SELECT industry FROM tickers WHERE symbol='00DS30'").fetchone()[0], "INDEX")

    def test_status_reports_lag(self):
        st = updater.data_status(self.c)
        self.assertEqual(st["last_date"], "2025-02-26")
        self.assertGreater(st["days_behind"], 0)
        self.assertEqual(st["rows_by_source"]["dse_csv"], repo.real_row_count(self.c))


if __name__ == "__main__":
    unittest.main()
