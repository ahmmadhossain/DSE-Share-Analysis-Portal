"""Price board module: session fields, status, filters, search and sorting."""

import unittest

from _market_data import AS_OF, build_db

from app.services import market, price_board
from dse_core.db import get_connection, init_db


class PriceBoardTests(unittest.TestCase):
    def setUp(self):
        market.clear_cache()
        self.c = build_db()
        # RISE carries DSE's own traded value and trade count for the last session; the others fall back to close x volume.
        self.c.execute("UPDATE ohlcv SET value=1.5, trades=42 WHERE symbol='RISE' AND timeframe='D' AND datetime=?", (AS_OF,))

    def rows(self, **kw):
        return {r["symbol"]: r for r in price_board.board(self.c, **kw)["rows"]}

    def test_rows_and_status(self):
        out = price_board.board(self.c)
        self.assertEqual(out["as_of"], AS_OF)
        self.assertEqual(out["breadth"], {"all": 4, "gainers": 1, "losers": 1, "unchanged": 1, "not_traded": 1})
        by = {r["symbol"]: r for r in out["rows"]}
        self.assertEqual(
            {s: r["status"] for s, r in by.items()}, {"RISE": "gainers", "FALL": "losers", "FLAT": "unchanged", "OLD": "not_traded"}
        )
        self.assertAlmostEqual(by["RISE"]["change_pct"], 5.0, places=1)
        self.assertEqual((by["RISE"]["value_mn"], by["RISE"]["trades"]), (1.5, 42))
        self.assertAlmostEqual(by["FLAT"]["value_mn"], 50 * 5000 / 1e6)  # estimated from close x volume
        self.assertIsNone(by["FLAT"]["trades"])
        self.assertEqual(by["FLAT"]["open"], 50.0)
        # OLD keeps its last close and date, but has no session fields
        self.assertEqual((by["OLD"]["close"], by["OLD"]["last_date"]), (30.0, "2025-03-28"))
        self.assertTrue(all(by["OLD"][f] is None for f in price_board.SESSION_FIELDS))
        self.assertEqual(out["totals"]["trades"], 42)
        self.assertEqual(out["sectors"], ["Bank", "Pharmaceuticals & Chemicals"])
        self.assertEqual(out["categories"], ["A", "B"])

    def test_filters(self):
        self.assertEqual(set(self.rows(sectors=["Bank"])), {"RISE", "FALL", "OLD"})
        self.assertEqual(set(self.rows(categories=["b"])), {"FALL"})
        self.assertEqual(set(self.rows(search="pharma")), {"FLAT"})  # matches the sector name
        self.assertEqual(set(self.rows(search=" ri ")), {"RISE"})
        self.assertEqual(set(self.rows(status="losers")), {"FALL"})
        self.assertEqual(set(self.rows(status="not_traded")), {"OLD"})
        out = price_board.board(self.c, sectors=["Bank"], status="gainers")
        self.assertEqual(out["count"], 1)
        self.assertEqual(out["breadth"]["all"], 3)  # breadth ignores the status filter

    def test_sorting(self):
        order = [r["symbol"] for r in price_board.board(self.c, sort="change_pct", descending=True)["rows"]]
        self.assertEqual(order, ["RISE", "FLAT", "FALL", "OLD"])  # no session change goes last
        order = [r["symbol"] for r in price_board.board(self.c, sort="change_pct")["rows"]]
        self.assertEqual(order, ["FALL", "FLAT", "RISE", "OLD"])
        self.assertEqual([r["symbol"] for r in price_board.board(self.c)["rows"]], ["FALL", "FLAT", "OLD", "RISE"])

    def test_bad_arguments(self):
        with self.assertRaises(ValueError):
            price_board.board(self.c, status="up")
        with self.assertRaises(ValueError):
            price_board.board(self.c, sort="rsi14")

    def test_empty_database(self):
        c = get_connection(":memory:")
        init_db(c)
        with self.assertRaises(market.NoMarketData):
            price_board.board(c)


if __name__ == "__main__":
    unittest.main()
