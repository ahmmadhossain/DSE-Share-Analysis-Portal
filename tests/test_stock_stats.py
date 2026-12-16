"""Stock page module: 52-week statistics and adjusted/unadjusted prices."""

import unittest

import numpy as np
from _market_data import build_db

from app.services import adjustments, market, stock_stats
from dse_core.db import repository as repo


class StockStatsTests(unittest.TestCase):
    def setUp(self):
        market.clear_cache()
        self.c = build_db()

    def test_symbol_stats_and_unadjusted_prices(self):
        st = stock_stats.symbol_stats(self.c, "FLAT")
        self.assertEqual((st["close"], st["high_52w"], st["returns_pct"]["30d"]), (50.0, 50.5, 0.0))
        self.c.execute("INSERT INTO price_adjustments (symbol, ex_date, ratio) VALUES ('FLAT', '2025-03-03', 0.5)")
        self.c.commit()
        raw = stock_stats.symbol_stats(self.c, "FLAT", adjusted=False)
        self.assertEqual(raw["close"], 50.0)  # after the ex-date: unchanged
        self.assertEqual(raw["high_52w"], 101.0)  # before it: back to the traded price
        self.assertEqual(raw["adjustments"], [{"ex_date": "2025-03-03", "ratio": 0.5}])
        df = repo.fetch_ohlcv(self.c, "FLAT", "D")
        un = adjustments.unadjust(df, adjustments.load(self.c, "FLAT"))
        before = df["datetime"] < "2025-03-03"
        self.assertTrue(np.allclose(un.loc[before, "close"], 100.0))
        self.assertTrue(np.allclose(un.loc[before, "volume"], 500.0))
        self.assertTrue(np.allclose(un.loc[~before, "close"], 50.0))


if __name__ == "__main__":
    unittest.main()
