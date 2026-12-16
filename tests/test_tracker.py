"""Watchlist and portfolio tracker module."""

import unittest

from _market_data import build_db

from app.services import market, tracker


class TrackerTests(unittest.TestCase):
    def setUp(self):
        market.clear_cache()
        self.c = build_db()

    def test_watchlist(self):
        tracker.watch(self.c, "RISE", note="breakout")
        tracker.watch(self.c, "OLD")
        tracker.watch(self.c, "FLAT", list_name="pharma")
        w = tracker.watchlist(self.c)
        self.assertEqual([i["symbol"] for i in w["items"]], ["RISE", "OLD"])
        self.assertEqual(w["items"][0]["note"], "breakout")
        self.assertAlmostEqual(w["items"][0]["change_pct"], 5.0, places=1)
        self.assertEqual(w["lists"], ["default", "pharma"])
        self.assertTrue(tracker.unwatch(self.c, "RISE"))
        self.assertFalse(tracker.unwatch(self.c, "RISE"))
        with self.assertRaises(LookupError):
            tracker.watch(self.c, "NOPE")

    def test_average_cost_and_profit_loss(self):
        tracker.add_trade(self.c, "default", "FLAT", "buy", 100, 40, "2025-01-02", fees=10)
        tracker.add_trade(self.c, "default", "FLAT", "buy", 100, 60, "2025-01-03", fees=10)
        tracker.add_trade(self.c, "default", "FLAT", "sell", 50, 70, "2025-02-03", fees=5)
        h = tracker.holdings(self.c)
        p = h["positions"][0]
        self.assertEqual(p["quantity"], 150)
        self.assertAlmostEqual(p["avg_cost"], 50.1)  # (4000 + 6000 + 20) / 200
        self.assertAlmostEqual(p["realized_pl"], 50 * 70 - 5 - 50 * 50.1)
        self.assertEqual(p["market_value"], 150 * 50)
        self.assertAlmostEqual(p["unrealized_pl"], 150 * 50 - 150 * 50.1)
        self.assertEqual(h["totals"]["market_value"], 7500)
        self.assertEqual(p["weight_pct"], 100.0)
        with self.assertRaises(tracker.TrackerError):
            tracker.add_trade(self.c, "default", "FLAT", "sell", 151, 50, "2025-03-03")
        tracker.add_trade(self.c, "default", "FLAT", "sell", 150, 50, "2025-03-03")
        h = tracker.holdings(self.c)
        self.assertEqual(h["positions"], [])
        self.assertEqual(h["closed"][0]["symbol"], "FLAT")

    def test_corporate_action_restates_trades(self):
        # bought 100 at 100 before a 1:1 bonus (ratio 0.5): today that is 200 shares at an average cost of 50
        tracker.add_trade(self.c, "default", "FLAT", "buy", 100, 100, "2025-01-02")
        self.c.execute("INSERT INTO price_adjustments (symbol, ex_date, ratio) VALUES ('FLAT', '2025-02-03', 0.5)")
        self.c.commit()
        p = tracker.holdings(self.c)["positions"][0]
        self.assertEqual((p["quantity"], p["avg_cost"], p["unrealized_pl"]), (200, 50, 0))
        tracker.add_trade(self.c, "default", "FLAT", "sell", 200, 55, "2025-03-03")  # after the bonus: 200 held
        self.assertAlmostEqual(tracker.holdings(self.c)["closed"][0]["realized_pl"], 1000)

    def test_portfolios_are_separate_and_trades_deletable(self):
        a = tracker.add_trade(self.c, "long term", "RISE", "buy", 10, 20, "2025-01-02")
        tracker.add_trade(self.c, "default", "FALL", "buy", 10, 30, "2025-01-02")
        self.assertEqual([p["symbol"] for p in tracker.holdings(self.c, "long term")["positions"]], ["RISE"])
        self.assertEqual(tracker.holdings(self.c)["portfolios"], ["default", "long term"])
        self.assertTrue(tracker.delete_trade(self.c, a))
        self.assertEqual(tracker.trades(self.c, "long term"), [])
        with self.assertRaises(LookupError):
            tracker.add_trade(self.c, "default", "NOPE", "buy", 1, 1)


if __name__ == "__main__":
    unittest.main()
