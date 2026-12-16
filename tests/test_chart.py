"""Interactive chart module: candles, overlays, adjusted/unadjusted prices, engine overlays and signal markers."""

import unittest

import numpy as np
import pandas as pd
from _market_data import AS_OF, build_db

from app.services import analysis, chart, market
from dse_core.config import get_config
from dse_core.db import repository as repo
from dse_core.indicators import bollinger, compute_indicators


class ChartTests(unittest.TestCase):
    def setUp(self):
        self.c = build_db()

    def test_daily_candles_and_overlays(self):
        out = chart.chart(self.c, "RISE", limit=100, engine=False)
        self.assertEqual((out["timeframe"], out["bars"], out["bars_available"], out["last_date"]), ("D", 100, 320, AS_OF))
        self.assertEqual(len(out["candles"]["close"]), 100)
        for key in ("sma50", "sma200", "ema20", "ema50", "bb_upper", "bb_middle", "bb_lower"):
            self.assertEqual(len(out["overlays"][key]), 100, key)
        for key in ("rsi", "macd", "macd_signal", "macd_hist", "volume_ma"):
            self.assertEqual(len(out["panels"][key]), 100, key)
        # same numbers as the engine's own functions on the stored bars
        d = repo.fetch_ohlcv(self.c, "RISE", "D")
        ind = compute_indicators(d, get_config()).tail(100)
        np.testing.assert_allclose(out["overlays"]["ema20"], ind["ema20"].round(4))
        np.testing.assert_allclose(out["panels"]["rsi"], ind["rsi"].round(4))
        self.assertAlmostEqual(out["overlays"]["sma50"][-1], d["close"].tail(50).mean(), places=3)
        self.assertAlmostEqual(out["overlays"]["bb_middle"][-1], d["close"].tail(20).mean(), places=3)
        self.assertAlmostEqual(out["overlays"]["bb_upper"][-1], bollinger(d["close"])["bb_upper"].iloc[-1], places=3)
        self.assertIsNone(out["engine"])
        self.assertEqual(out["signals"], [])

    def test_periods_and_short_history(self):
        out = chart.chart(self.c, "RISE", limit=500, sma_periods=[10], ema_periods=[], bb_period=10, bb_std=1.5, engine=False)
        self.assertEqual(out["bars"], 320)  # never more than stored
        self.assertEqual(set(out["overlays"]), {"sma10", "bb_upper", "bb_middle", "bb_lower"})
        self.assertEqual(out["params"]["bollinger"], {"period": 10, "std": 1.5})
        self.assertIsNone(out["overlays"]["sma10"][8])
        self.assertIsNotNone(out["overlays"]["sma10"][9])

    def test_weekly_and_monthly_are_derived(self):
        w = chart.chart(self.c, "FALL", timeframe="W", engine=False)
        m = chart.chart(self.c, "FALL", timeframe="M", engine=False)
        self.assertTrue(60 <= w["bars"] <= 70)
        self.assertTrue(14 <= m["bars"] <= 17)
        self.assertEqual(m["candles"]["datetime"][-1], "2025-03-01")  # bars are keyed by the first day of the month
        self.assertAlmostEqual(m["candles"]["close"][-1], 20.0, places=2)

    def test_unadjusted_prices(self):
        self.c.execute("INSERT INTO price_adjustments (symbol, ex_date, ratio) VALUES ('FLAT', '2025-03-03', 0.5)")
        adj = chart.chart(self.c, "FLAT", limit=60, engine=False)
        raw = chart.chart(self.c, "FLAT", limit=60, adjusted=False, engine=False)
        dates = raw["candles"]["datetime"]
        before = dates.index("2025-02-28")
        self.assertAlmostEqual(raw["candles"]["close"][before], 100.0)  # 50 adjusted / 0.5
        self.assertAlmostEqual(raw["candles"]["volume"][before], adj["candles"]["volume"][before] * 0.5)
        self.assertEqual(raw["candles"]["close"][-1], adj["candles"]["close"][-1])  # after the ex-date nothing changes
        self.assertAlmostEqual(raw["overlays"]["bb_middle"][before], adj["overlays"]["bb_middle"][before] * 2)
        self.assertEqual(raw["panels"]["rsi"], adj["panels"]["rsi"])  # oscillators stay on adjusted data
        self.assertEqual(raw["adjustments"], [{"ex_date": "2025-03-03", "ratio": 0.5}])

    def test_engine_overlays(self):
        out = chart.chart(self.c, "FALL", limit=200)
        eng = out["engine"]
        self.assertIn(eng["signal"]["action"], ("Buy", "Sell", "Hold", "Watchlist"))
        self.assertEqual(eng["signal"]["as_of"], AS_OF)
        self.assertIn("stop_loss", eng["plan"])
        self.assertIsNotNone(eng["structure"])
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM final_signals").fetchone()[0], 0)  # the chart never writes
        # Fibonacci comes from the same engine run as the analysis page
        res = analysis.run_analysis(self.c, "FALL", persist=False)["results"]["D"]
        expected = [round(float(f["price"]), 4) for f in res["fib"]]
        self.assertEqual([lv["price"] for lv in (eng["fibonacci"] or {"levels": []})["levels"]], expected)
        # too few monthly bars for the engines: candles still come back, with a note
        m = chart.chart(self.c, "FALL", timeframe="M")
        self.assertIsNone(m["engine"]["fibonacci"])
        self.assertIn("too few M bars", m["engine_note"])

    def test_signal_history_markers(self):
        result = analysis.run_analysis(self.c, "RISE", persist=True)
        self.assertEqual(result["as_of"], AS_OF)
        self.c.execute(
            "INSERT INTO final_signals (symbol, datetime, context_timeframe, action, score) VALUES ('RISE', '2025-03-12', 'D', 'Buy', 70)"
        )
        self.c.execute(
            "INSERT INTO final_signals (symbol, datetime, context_timeframe, action, score) VALUES ('RISE', '2020-01-01', 'D', 'Sell', 20)"
        )
        d = chart.chart(self.c, "RISE", limit=60, engine=False)["signals"]
        self.assertEqual([(s["datetime"], s["action"]) for s in d][0], ("2025-03-12", "Buy"))  # older than the window: left out
        self.assertEqual(d[-1]["bar"], AS_OF)
        w = chart.chart(self.c, "RISE", timeframe="W", engine=False)["signals"]
        week = pd.Timestamp("2025-03-12")
        self.assertEqual(w[0]["bar"], (week - pd.Timedelta(days=(week.weekday() + 1) % 7)).strftime("%Y-%m-%d"))  # Sunday start

    def test_bad_input(self):
        with self.assertRaises(ValueError):
            chart.chart(self.c, "RISE", timeframe="H")
        with self.assertRaises(ValueError):
            chart.chart(self.c, "RISE", sma_periods=[1])
        with self.assertRaises(ValueError):
            chart.chart(self.c, "RISE", bb_std=9)
        with self.assertRaises(analysis.UnknownSymbol):
            chart.chart(self.c, "NOPE")
        repo.upsert_ticker_meta(self.c, "EMPTY", "Bank", "A", "EQ")
        with self.assertRaises(market.NoMarketData):
            chart.chart(self.c, "EMPTY")


if __name__ == "__main__":
    unittest.main()
