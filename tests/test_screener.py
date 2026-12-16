"""Screener module: filters, sorting, presets and saved screens."""

import unittest

from _market_data import AS_OF, build_db

from app.services import market, screener


class ScreenerTests(unittest.TestCase):
    def setUp(self):
        market.clear_cache()
        self.c = build_db()

    def symbols(self, filters, **kw):
        return [r["symbol"] for r in screener.run(self.c, filters, **kw)["rows"]]

    def test_filters(self):
        self.assertEqual(self.symbols({"rsi_max": 30}), ["FALL"])
        self.assertEqual(self.symbols({"min_rel_volume": 2, "traded_today": True}), ["FLAT"])
        self.assertEqual(sorted(self.symbols({"sectors": ["Bank"], "traded_today": True})), ["FALL", "RISE"])
        self.assertEqual(self.symbols({"categories": ["B"]}), ["FALL"])
        self.assertEqual(self.symbols({"within_pct_of_52w_high": 3, "ret_365d_min": 10}), ["RISE"])
        self.assertEqual(self.symbols({"price_min": 45, "price_max": 60}), ["FLAT"])
        self.assertEqual(self.symbols({}, sort_by="change_pct")[0], "RISE")

    def test_signal_filter_needs_stored_signals(self):
        out = screener.run(self.c, {"signals": ["Buy"]})
        self.assertEqual(out["matches"], 0)
        self.assertTrue(out["notes"])
        self.c.execute(
            "INSERT INTO final_signals (symbol, datetime, context_timeframe, action, score, confidence) VALUES ('RISE', ?, 'D', 'Buy', 72, 65)",
            (AS_OF,),
        )
        self.c.commit()
        self.assertEqual(self.symbols({"signals": ["Buy"], "signal_score_min": 70}), ["RISE"])

    def test_bad_sort_column(self):
        with self.assertRaises(ValueError):
            screener.run(self.c, {}, sort_by="name; DROP TABLE x")

    def test_saved_screens(self):
        screener.save_screen(self.c, "my oversold", {"rsi_max": 30})
        screener.save_screen(self.c, "my oversold", {"rsi_max": 25})  # overwrite
        saved = screener.list_screens(self.c)
        self.assertEqual(saved["saved"][0]["filters"], {"rsi_max": 25})
        self.assertTrue(saved["presets"])
        self.assertEqual(screener.get_screen(self.c, "my oversold"), {"rsi_max": 25})
        self.assertEqual(screener.get_screen(self.c, "Oversold (RSI below 30)"), {"rsi_max": 30})
        self.assertTrue(screener.delete_screen(self.c, "my oversold"))
        self.assertFalse(screener.delete_screen(self.c, "my oversold"))


if __name__ == "__main__":
    unittest.main()
