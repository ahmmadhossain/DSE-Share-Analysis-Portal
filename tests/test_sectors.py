"""Sector performance module."""

import unittest

from _market_data import build_db

from app.services import market, sectors


class SectorTests(unittest.TestCase):
    def setUp(self):
        market.clear_cache()
        self.c = build_db()

    def test_sectors(self):
        out = sectors.performance(self.c)
        by = {r["sector"]: r for r in out["sectors"]}
        self.assertEqual(set(by), {"Bank", "Pharmaceuticals & Chemicals"})
        self.assertEqual((by["Bank"]["symbols"], by["Bank"]["traded"]), (3, 2))
        self.assertEqual((by["Bank"]["advancers"], by["Bank"]["decliners"]), (1, 1))
        self.assertAlmostEqual(sum(r["turnover_share_pct"] for r in out["sectors"]), 100.0, places=2)


if __name__ == "__main__":
    unittest.main()
