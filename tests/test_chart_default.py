"""Chart page default share: the latest session's top category A gainer, from the cached price board."""

import sys
import unittest
from pathlib import Path

from _market_data import AS_OF, build_db

from app.services import market, price_board

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "frontend"))
from chart_default import BOARD_PARAMS, default_symbol, pick_note, top_a_gainer  # noqa: E402

sys.path.pop(0)


def row(symbol, pct, category="A", value=1.0, status=None):
    status = status or ("gainers" if pct and pct > 0 else "losers" if pct and pct < 0 else "unchanged")
    return {"symbol": symbol, "category": category, "change_pct": pct, "value_mn": value, "status": status, "last_date": AS_OF}


class TopGainerTests(unittest.TestCase):
    def test_picks_the_biggest_a_category_gain(self):
        rows = [row("BIGB", 9.9, category="B"), row("AONE", 3.0), row("ATWO", 6.5), row("ADOWN", -2.0)]
        self.assertEqual(top_a_gainer(rows, ["BIGB", "AONE", "ATWO", "ADOWN"])["symbol"], "ATWO")

    def test_ties_go_to_higher_traded_value_then_code(self):
        rows = [row("ZED", 5.0, value=10.0), row("ALPHA", 5.0, value=2.0), row("BETA", 5.0, value=10.0)]
        self.assertEqual(top_a_gainer(rows, ["ZED", "ALPHA", "BETA"])["symbol"], "BETA")

    def test_skips_untraded_missing_and_unlisted_shares(self):
        rows = [
            row("OLD", None, status="not_traded"),
            {"symbol": "NOCAT", "category": None, "change_pct": 8.0},
            row("GONE", 7.0),  # not in the chart's share list
            row("NAN", float("nan")),
            row("OK", 1.0),
        ]
        self.assertEqual(top_a_gainer(rows, ["OLD", "NOCAT", "NAN", "OK"])["symbol"], "OK")

    def test_fallbacks(self):
        self.assertEqual(default_symbol(None, ["ACI", "GP"]), ("GP", None))
        self.assertEqual(default_symbol({"rows": []}, ["ACI", "BXPHARMA"]), ("ACI", None))
        self.assertEqual(default_symbol({"rows": [row("OLD", None, status="not_traded")]}, []), (None, None))

    def test_notes_in_both_languages(self):
        up, down = row("ATWO", 6.5), row("ADOWN", -2.0)
        self.assertIn("ATWO +6.50%", pick_note(up, AS_OF))
        self.assertIn("top A-category gainer on 2025-03-31", pick_note(up, AS_OF))
        self.assertIn("ATWO +6.50%", pick_note(up, AS_OF, "bn"))
        self.assertIn("সর্বোচ্চ উত্থান", pick_note(up, AS_OF, "bn"))
        self.assertIn("no A-category share rose", pick_note(down, AS_OF))
        self.assertIn("বাড়েনি", pick_note(down, AS_OF, "bn"))


class PriceBoardIntegrationTests(unittest.TestCase):
    def test_uses_the_price_board_answer(self):
        market.clear_cache()
        conn = build_db()  # RISE (A) +5%, FLAT (A) unchanged, FALL (B) down, OLD (A) not traded
        p = BOARD_PARAMS
        board = price_board.board(conn, categories=p["category"], sort=p["sort"], descending=p["order"] == "desc")
        symbol, pick = default_symbol(board, ["FALL", "FLAT", "OLD", "RISE"])
        self.assertEqual(symbol, "RISE")
        self.assertAlmostEqual(pick["change_pct"], 5.0, places=1)
        self.assertIn(f"RISE {pick['change_pct']:+.2f}%", pick_note(pick, board["as_of"]))


if __name__ == "__main__":
    unittest.main()
