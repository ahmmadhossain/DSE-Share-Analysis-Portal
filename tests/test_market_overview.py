"""Market Overview module: snapshot, movers, breadth, 52-week extremes and returns."""

import unittest

from _market_data import AS_OF, build_db

from app.services import market
from dse_core.db import get_connection, init_db
from dse_core.db import repository as repo


class MarketOverviewTests(unittest.TestCase):
    def setUp(self):
        market.clear_cache()
        self.c = build_db()

    def test_snapshot_values(self):
        as_of, snap = market.snapshot(self.c)
        self.assertEqual(as_of, AS_OF)
        s = snap.set_index("symbol")
        self.assertAlmostEqual(s.loc["RISE", "change_pct"], 5.0, places=1)
        self.assertAlmostEqual(s.loc["FLAT", "rel_volume"], 5.0)
        self.assertAlmostEqual(s.loc["FLAT", "ret_30d"], 0.0)
        self.assertGreater(s.loc["RISE", "ret_365d"], 0)
        self.assertLess(s.loc["FALL", "ret_365d"], 0)
        self.assertGreater(s.loc["RISE", "rsi14"], 70)
        self.assertLess(s.loc["FALL", "rsi14"], 30)
        self.assertEqual(s.loc["OLD", "last_date"], "2025-03-28")

    def test_overview(self):
        o = market.overview(self.c, top=5)
        self.assertEqual((o["universe"], o["traded"]), (4, 3))  # OLD did not trade on the last day
        self.assertEqual(o["breadth"], {"advancers": 1, "decliners": 1, "unchanged": 1})
        self.assertEqual(o["gainers"][0]["symbol"], "RISE")
        self.assertEqual(o["losers"][0]["symbol"], "FALL")
        self.assertEqual(o["most_traded"][0]["symbol"], "FLAT")  # 5000 x 50 BDT
        self.assertEqual([r["symbol"] for r in o["volume_spikes"]], ["FLAT"])
        self.assertIn("RISE", [r["symbol"] for r in o["at_52w_high"]])
        self.assertIn("FALL", [r["symbol"] for r in o["at_52w_low"]])
        self.assertEqual(o["returns"]["365d"]["best"][0]["symbol"], "RISE")
        self.assertEqual(o["returns"]["365d"]["worst"][0]["symbol"], "FALL")

    def test_snapshot_cache_follows_new_data(self):
        _, a = market.snapshot(self.c)
        self.assertIs(market.snapshot(self.c)[1], a)
        repo.bulk_upsert_daily(self.c, [("FLAT", "2025-04-01", 55, 56, 54, 55, 900.0, None, None, "dse")])
        as_of, b = market.snapshot(self.c)
        self.assertEqual(as_of, "2025-04-01")
        self.assertIsNot(a, b)

    def test_empty_database(self):
        c = get_connection(":memory:")
        init_db(c)
        with self.assertRaises(market.NoMarketData):
            market.overview(c)


if __name__ == "__main__":
    unittest.main()
