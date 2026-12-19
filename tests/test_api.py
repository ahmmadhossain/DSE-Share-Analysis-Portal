"""HTTP contract tests (need fastapi + httpx; skipped automatically when they are not installed)."""

import os
import sqlite3
import tempfile
import unittest
from unittest import mock

_tmp = tempfile.mkdtemp()
_fixture = os.path.join(os.path.dirname(__file__), "fixtures", "dse_sample.csv")
os.environ.update(
    {
        "DB_PATH": os.path.join(_tmp, "api.db"),
        "MODEL_URL": "http://127.0.0.1:1",
        "DSE_CSV_PATH": _fixture,
        "AUTO_UPDATE": "false",
        # no start-up signal scan in the background: the tests change the data under it
        "WARM_SIGNAL_CACHE": "false",
    }
)

try:
    from fastapi.testclient import TestClient

    from app import settings
    from app.main import app

    HAVE_WEB = True
except ImportError:  # pragma: no cover
    HAVE_WEB = False


@unittest.skipUnless(HAVE_WEB, "fastapi/httpx not installed")
class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ctx = TestClient(app)
        cls.client = cls.ctx.__enter__()  # runs lifespan: creates DB and imports the DSE fixture CSV

    @classmethod
    def tearDownClass(cls):
        cls.ctx.__exit__(None, None, None)

    def test_health_reports_model_unreachable_but_ok(self):
        r = self.client.get("/health")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["status"], "ok")
        self.assertFalse(r.json()["model"]["reachable"])
        self.assertIn("X-Request-ID", r.headers)

    def test_tickers_seeded_from_dse_csv(self):
        body = self.client.get("/api/v1/tickers").json()
        self.assertTrue({"GP", "SQURPHARMA", "BRACBANK", "AMCL(PRAN)"} <= {t["symbol"] for t in body["tickers"]})
        self.assertEqual(body["synthetic_rows"], 0)
        self.assertEqual(body["last_date"], "2025-02-26")

    def test_tickers_can_list_indices_first_even_when_inactive(self):
        with sqlite3.connect(os.environ["DB_PATH"]) as c:  # index rows stopped updating, so they are marked inactive
            for sym, name in (("00DS30", "DS30 index"), ("00DSEX", "DSEX index"), ("00DSES", "DSES (Shariah) index")):
                c.execute(
                    "INSERT OR IGNORE INTO tickers (symbol, name, sector, industry, is_active) VALUES (?, ?, 'Index', 'INDEX', 0)",
                    (sym, name),
                )
        default = [t["symbol"] for t in self.client.get("/api/v1/tickers").json()["tickers"]]
        self.assertNotIn("00DSEX", default)
        listed = [t["symbol"] for t in self.client.get("/api/v1/tickers", params={"include_indices": True}).json()["tickers"]]
        self.assertEqual(listed[:2], ["00DSEX", "00DS30"])  # DSEX first: the home page selects it by default
        self.assertEqual(listed[2:], default)  # DSES and DSMEX are not offered

    def test_data_status_and_symbol_with_parentheses(self):
        st = self.client.get("/api/v1/data/status").json()
        self.assertEqual(st["last_date"], "2025-02-26")
        self.assertFalse(st["is_current"])
        self.assertEqual(self.client.get("/api/v1/analysis/AMCL(PRAN)", params={"limit": 60}).status_code, 200)
        self.assertEqual(self.client.post("/api/v1/data/demo").status_code, 404)  # demo endpoint removed

    def test_analysis_shape_and_graceful_ai_fallback(self):
        r = self.client.get("/api/v1/analysis/GP", params={"limit": 100})
        self.assertEqual(r.status_code, 200)
        b = r.json()
        self.assertIsNone(b["ai"])  # model service down: rules only
        self.assertEqual(len(b["chart"]["candles"]["close"]), 100)
        self.assertLess(b["plan"]["stop_loss"], b["plan"]["entry"])

    def test_validation_errors(self):
        self.assertEqual(self.client.get("/api/v1/analysis/NOPE").status_code, 404)
        self.assertEqual(self.client.get("/api/v1/analysis/bad!symbol").status_code, 422)
        self.assertEqual(self.client.get("/api/v1/analysis/GP", params={"timeframe": "X"}).status_code, 422)
        self.assertEqual(self.client.get("/api/v1/analysis/GP", params={"limit": 5}).status_code, 422)
        self.assertEqual(self.client.post("/api/v1/portfolio/plan", json={"capital": -5}).status_code, 422)

    def test_signals_and_portfolio(self):
        s = self.client.get("/api/v1/signals").json()
        self.assertEqual(len(s["signals"]) + len(s["skipped"]), len(self.client.get("/api/v1/tickers").json()["tickers"]))
        p = self.client.post("/api/v1/portfolio/plan", json={"capital": 1_000_000, "max_holdings": 3, "save": True}).json()
        self.assertLessEqual(len(p["allocations"]), 3)
        self.assertGreaterEqual(p["cash"], 0)

    def test_csv_import_and_bad_csv(self):
        csv = "symbol,date,open,high,low,close,volume\nZZZ,2025-01-05,10,11,9,10.5,1000\n"
        r = self.client.post("/api/v1/data/import", files={"file": ("p.csv", csv, "text/csv")})
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.json()["rows_written"], 1)
        bad = self.client.post("/api/v1/data/import", files={"file": ("p.csv", "a,b\n1,2\n", "text/csv")})
        self.assertEqual(bad.status_code, 422)

    def _daily_rows(self) -> int:
        with sqlite3.connect(os.environ["DB_PATH"]) as c:
            return c.execute("SELECT COUNT(*) FROM ohlcv WHERE timeframe='D'").fetchone()[0]

    def test_large_dse_upload_uses_bulk_import_without_duplicates(self):
        before = self._daily_rows()
        with open(_fixture, "rb") as fh, mock.patch.object(settings, "SMALL_UPLOAD_BYTES", 1000):  # fixture counts as "large"
            r = self.client.post("/api/v1/data/import", files={"file": ("dse_data.csv", fh, "text/csv")})
        self.assertEqual(r.status_code, 201, r.text)
        b = r.json()
        self.assertEqual(b["file"], "dse_data.csv")  # bulk path, named after the upload, not the temp file
        self.assertGreater(b["rows_written"], 0)
        self.assertEqual(b["rows_rejected"], b["rows_in"] - b["rows_out"])
        self.assertEqual(self._daily_rows(), before)  # same file again: upsert, no new rows

    def test_upload_over_limit_is_413(self):
        with mock.patch.object(settings, "MAX_UPLOAD_BYTES", 100):
            r = self.client.post("/api/v1/data/import", files={"file": ("p.csv", "symbol,date\n" + "x" * 200, "text/csv")})
        self.assertEqual(r.status_code, 413)
        self.assertEqual(self.client.get("/health").status_code, 200)

    def test_model_endpoints_when_service_down(self):
        self.assertEqual(self.client.get("/api/v1/model/info").status_code, 503)

    def test_market_overview(self):
        o = self.client.get("/api/v1/market/overview", params={"top": 3}).json()
        self.assertEqual(o["as_of"], "2025-02-26")
        self.assertLessEqual(len(o["gainers"]), 3)
        self.assertEqual(set(o["returns"]), {"7d", "30d", "90d", "365d"})
        self.assertEqual(self.client.get("/api/v1/market/overview", params={"top": 0}).status_code, 422)

    def test_sector_performance(self):
        sec = self.client.get("/api/v1/market/sectors").json()["sectors"]
        self.assertIn("Bank", {r["sector"] for r in sec})

    def test_price_board(self):
        b = self.client.get("/api/v1/market/price-board").json()
        self.assertEqual(b["breadth"]["all"], b["count"])
        self.assertEqual(len(b["rows"]), b["count"])
        gp = self.client.get("/api/v1/market/price-board", params={"search": "GP", "sort": "change_pct", "order": "desc"}).json()
        self.assertIn("GP", {r["symbol"] for r in gp["rows"]})
        banks = self.client.get("/api/v1/market/price-board", params={"sector": "Bank", "status": "gainers"}).json()
        self.assertTrue(all(r["sector"] == "Bank" and r["status"] == "gainers" for r in banks["rows"]))
        self.assertEqual(self.client.get("/api/v1/market/price-board", params={"status": "up"}).status_code, 422)
        self.assertEqual(self.client.get("/api/v1/market/price-board", params={"category": "X"}).status_code, 422)

    def test_chart(self):
        b = self.client.get("/api/v1/chart/GP", params={"limit": 120, "sma": [10, 30], "ema": 20}).json()
        self.assertEqual((b["symbol"], b["timeframe"], b["bars"]), ("GP", "D", 120))
        self.assertEqual(b["last_date"], b["candles"]["datetime"][-1])
        self.assertEqual(set(b["overlays"]), {"sma10", "sma30", "ema20", "bb_upper", "bb_middle", "bb_lower"})
        self.assertEqual(len(b["panels"]["rsi"]), 120)
        self.assertIn(b["engine"]["signal"]["action"], ("Buy", "Sell", "Hold", "Watchlist"))
        self.assertLess(b["engine"]["plan"]["stop_loss"], b["engine"]["plan"]["entry"])
        w = self.client.get("/api/v1/chart/GP", params={"timeframe": "W", "engine": "false", "adjusted": "false"}).json()
        self.assertEqual((w["timeframe"], w["adjusted"], w["engine"]), ("W", False, None))
        self.assertEqual(self.client.get("/api/v1/chart/GP", params={"timeframe": "H"}).status_code, 422)
        self.assertEqual(self.client.get("/api/v1/chart/GP", params={"sma": 1}).status_code, 422)
        self.assertEqual(self.client.get("/api/v1/chart/NOSUCH").status_code, 404)

    def test_seasonality(self):
        b = self.client.get("/api/v1/seasonality/GP", params={"years": 3}).json()
        self.assertEqual(b["symbol"], "GP")
        self.assertTrue(1 <= b["years_shown"] <= 3)
        self.assertEqual(len(b["years"][0]["cumulative_pct"]), 12)
        self.assertEqual(len(b["month_stats"]), 12)
        self.assertEqual(self.client.get("/api/v1/seasonality/GP", params={"years": 0}).status_code, 422)
        self.assertEqual(self.client.get("/api/v1/seasonality/NOSUCH").status_code, 404)

    def test_screener_and_saved_screens(self):
        r = self.client.post("/api/v1/screener", json={"filters": {"sectors": ["Bank"]}}).json()
        self.assertEqual([x["symbol"] for x in r["rows"]], ["BRACBANK"])
        self.assertEqual(self.client.post("/api/v1/screener", json={"filters": {"rsi_max": 101}}).status_code, 422)
        self.assertEqual(self.client.post("/api/v1/screener", json={"filters": {"unknown": 1}}).status_code, 422)
        self.assertEqual(self.client.post("/api/v1/screener", json={"sort_by": "nope"}).status_code, 422)
        self.assertEqual(self.client.put("/api/v1/screens/Banks", json={"sectors": ["Bank"]}).status_code, 200)
        saved = self.client.get("/api/v1/screens").json()
        self.assertEqual(saved["saved"][0], {**saved["saved"][0], "name": "Banks", "filters": {"sectors": ["Bank"]}})
        r = self.client.post("/api/v1/screener", json={"saved_name": "Banks"}).json()
        self.assertEqual(r["matches"], 1)
        self.assertEqual(self.client.post("/api/v1/screener", json={"saved_name": "Nope"}).status_code, 404)
        self.assertEqual(self.client.delete("/api/v1/screens/Banks").status_code, 204)
        self.assertEqual(self.client.delete("/api/v1/screens/Banks").status_code, 404)

    def test_stock_stats(self):
        st = self.client.get("/api/v1/stats/GP").json()
        self.assertLessEqual(st["low_52w"], st["close"])
        self.assertLessEqual(st["close"], st["high_52w"])
        self.assertIs(self.client.get("/api/v1/stats/GP", params={"adjusted": False}).json()["adjusted"], False)
        self.assertEqual(self.client.get("/api/v1/stats/NOPE").status_code, 404)

    def test_unadjusted_chart_and_ohlcv(self):
        a = self.client.get("/api/v1/analysis/SQURPHARMA", params={"limit": 50}).json()["chart"]
        self.assertTrue(a["adjusted"])
        with sqlite3.connect(os.environ["DB_PATH"]) as c:
            c.execute("INSERT OR REPLACE INTO price_adjustments (symbol, ex_date, ratio) VALUES ('SQURPHARMA', '2025-02-20', 0.5)")
        try:
            u = self.client.get("/api/v1/analysis/SQURPHARMA", params={"limit": 50, "adjusted": False}).json()["chart"]
            self.assertFalse(u["adjusted"])
            i = u["candles"]["datetime"].index("2025-02-19")
            self.assertAlmostEqual(u["candles"]["close"][i], a["candles"]["close"][i] * 2, places=2)
            self.assertEqual(u["candles"]["close"][-1], a["candles"]["close"][-1])
            bars = self.client.get("/api/v1/ohlcv/SQURPHARMA", params={"limit": 10, "adjusted": False}).json()["bars"]
            self.assertEqual(bars[0]["datetime"], a["candles"]["datetime"][-10])
            self.assertAlmostEqual(bars[0]["close"], a["candles"]["close"][-10] * 2, places=2)
        finally:
            with sqlite3.connect(os.environ["DB_PATH"]) as c:
                c.execute("DELETE FROM price_adjustments WHERE symbol='SQURPHARMA'")

    def test_watchlist_and_portfolio_tracker(self):
        w = self.client.post("/api/v1/watchlist", json={"symbol": "GP", "note": "dividend"})
        self.assertEqual(w.status_code, 201)
        self.assertEqual(w.json()["items"][0]["symbol"], "GP")
        self.assertEqual(self.client.post("/api/v1/watchlist", json={"symbol": "NOPE"}).status_code, 404)
        self.assertEqual(self.client.delete("/api/v1/watchlist/GP").status_code, 204)
        self.assertEqual(self.client.get("/api/v1/watchlist").json()["items"], [])

        body = {
            "symbol": "BRACBANK",
            "side": "buy",
            "quantity": 1000,
            "price": 50,
            "trade_date": "2025-01-05",
            "portfolio_name": "api test",
        }
        r = self.client.post("/api/v1/trades", json=body)
        self.assertEqual(r.status_code, 201, r.text)
        pos = r.json()["positions"][0]
        self.assertEqual((pos["quantity"], pos["avg_cost"], pos["last_close"]), (1000, 50, 52.4))
        self.assertAlmostEqual(pos["unrealized_pl"], 2400)
        oversell = {**body, "side": "sell", "quantity": 5000}
        self.assertEqual(self.client.post("/api/v1/trades", json=oversell).status_code, 422)
        self.assertEqual(self.client.post("/api/v1/trades", json={**body, "trade_date": "2999-01-01"}).status_code, 422)
        self.assertEqual(self.client.post("/api/v1/trades", json={**body, "quantity": -1}).status_code, 422)
        trades = self.client.get("/api/v1/trades", params={"portfolio_name": "api test"}).json()["trades"]
        self.assertEqual(self.client.delete(f"/api/v1/trades/{trades[0]['id']}").status_code, 204)
        self.assertEqual(self.client.get("/api/v1/holdings", params={"portfolio_name": "api test"}).json()["positions"], [])

    def test_news_and_company_data(self):
        from app.services import company_data
        from app.services.dse_company import Announcement

        st = self.client.get("/api/v1/news/status").json()
        self.assertFalse(st["auto_update"])  # follows AUTO_UPDATE=false: no requests to the DSE site in tests
        conn = sqlite3.connect(settings.DB_PATH)
        conn.row_factory = sqlite3.Row
        company_data.store_announcements(
            conn, [Announcement("GP", "2025-02-02", "Q2 Financials", "EPS was Tk. 10.00 as against Tk. 8.00", "Financials")]
        )
        conn.close()
        feed = self.client.get("/api/v1/news", params={"symbol": "GP", "event_type": "earnings"}).json()
        self.assertEqual((feed["count"], feed["items"][0]["sentiment_label"]), (1, "positive"))
        self.assertEqual(self.client.get("/api/v1/news", params={"event_type": "gossip"}).status_code, 422)
        ev = self.client.get("/api/v1/company/GP/events", params={"horizons": [1, 5]}).json()
        self.assertEqual(ev["horizons"], [1, 5])
        self.assertEqual(ev["events"][0]["status"], "ok")
        self.assertIn("car_5", ev["events"][0])
        self.assertEqual(self.client.get("/api/v1/company/GP/events", params={"horizons": [0]}).status_code, 422)
        self.assertEqual(self.client.get("/api/v1/company/NOPE/events").status_code, 404)
        self.assertEqual(self.client.get("/api/v1/company/GP/financials").status_code, 404)  # no company page read yet
        study = self.client.get("/api/v1/events/study", params={"since": "2020-01-01"}).json()
        self.assertEqual(study["events_measured"], 1)

    def test_import_url_refuses_internal_addresses(self):
        for url in ("http://example.com/x.csv", "https://127.0.0.1:8000/health", "https://169.254.169.254/latest/meta-data/"):
            r = self.client.post("/api/v1/data/import-url", json={"url": url})
            self.assertEqual(r.status_code, 422, url)

    def test_api_key_is_enforced_only_when_configured(self):
        self.assertEqual(self.client.get("/api/v1/data/status").status_code, 200)  # default: open
        with mock.patch.object(settings, "API_KEY", "s3cret-key"):
            self.assertEqual(self.client.get("/health").status_code, 200)
            self.assertEqual(self.client.get("/openapi.json").status_code, 200)
            self.assertEqual(self.client.get("/api/v1/data/status").status_code, 401)
            self.assertEqual(self.client.post("/api/v1/model/train").status_code, 401)
            self.assertEqual(self.client.get("/api/v1/data/status", headers={"X-API-Key": "wrong"}).status_code, 401)
            self.assertEqual(self.client.get("/api/v1/data/status", headers={"X-API-Key": "s3cret-key"}).status_code, 200)


if __name__ == "__main__":
    unittest.main()
