"""Price seasonality: cumulative change from the previous year's close, month by month, and the best month."""

import unittest

import pandas as pd

from app.services import analysis, market, seasonality
from dse_core.db import get_connection, init_db
from dse_core.db import repository as repo


def _db(closes: dict[str, float]) -> object:
    """One share, SEAS, with a daily close on each given date."""
    c = get_connection(":memory:")
    init_db(c)
    repo.upsert_ticker_meta(c, "SEAS", "Bank", "A", "EQ")
    repo.upsert_ticker_meta(c, "EMPTY", "Bank", "A", "EQ")
    rows = [("SEAS", d, v, v, v, v, 1000.0, None, None, "dse") for d, v in closes.items()]
    repo.bulk_upsert_daily(c, rows)
    return c


def _month_ends(year: int, values: list[float]) -> dict[str, float]:
    """A close on the 10th and on the last business day of each month; the month-end one is `values[m]`."""
    out = {}
    for m, v in enumerate(values, 1):
        out[f"{year}-{m:02d}-10"] = v * 0.9  # mid-month noise that must not matter
        out[str((pd.Timestamp(year, m, 1) + pd.offsets.BMonthEnd(0)).date())] = v
    return out


class SeasonalityTests(unittest.TestCase):
    def setUp(self):
        y2022 = [100.0] * 12
        y2023 = [110, 110, 99, 99, 99, 99, 99, 120, 120, 120, 120, 132]  # Aug +21.21%, Mar -10%, Dec +10%
        y2024 = [132, 132, 132, 132, 132, 132, 132, 145.2, 145.2, 145.2, 145.2, 145.2]  # Aug +10%
        y2025 = [145.2, 130.68, 130.68]  # partial year: Feb -10%, nothing after March
        closes = _month_ends(2022, y2022) | _month_ends(2023, y2023) | _month_ends(2024, y2024) | _month_ends(2025, y2025)
        self.c = _db(closes)

    def test_cumulative_lines_from_previous_close(self):
        out = seasonality.seasonality(self.c, "SEAS", years=3)
        self.assertEqual([y["year"] for y in out["years"]], [2023, 2024, 2025])
        self.assertEqual((out["years_shown"], out["years_available"]), (3, 4))
        y23 = out["years"][0]
        self.assertEqual(y23["base_close"], 100.0)  # last close of 2022
        self.assertEqual(y23["cumulative_pct"][0], 10.0)  # Jan is the January return itself
        self.assertEqual(y23["cumulative_pct"][2], -1.0)
        self.assertEqual(y23["cumulative_pct"][11], 32.0)
        self.assertEqual(y23["year_change_pct"], 32.0)
        self.assertEqual(y23["monthly_pct"][2], -10.0)
        self.assertEqual(y23["monthly_pct"][7], 21.21)
        y25 = out["years"][2]
        self.assertEqual(y25["months_stored"], 3)
        self.assertEqual(y25["cumulative_pct"][3:], [None] * 9)  # the current year stops at the last stored month
        self.assertEqual(y25["year_change_pct"], -10.0)

    def test_best_month_and_consistency(self):
        out = seasonality.seasonality(self.c, "SEAS", years=3)
        best = out["best_month"]
        self.assertEqual((best["name"], best["positive_years"], best["years"]), ("Aug", 2, 2))
        self.assertAlmostEqual(best["avg_pct"], (21.21 + 10.0) / 2, places=2)
        self.assertEqual(out["worst_month"]["name"], "Feb")  # 0, 0, -10
        jan = out["month_stats"][0]
        self.assertEqual((jan["years"], jan["positive_years"]), (3, 1))

    def test_first_stored_year_uses_its_first_close(self):
        out = seasonality.seasonality(self.c, "SEAS", years=15)
        y22 = out["years"][0]
        self.assertEqual((y22["year"], y22["base_close"]), (2022, 90.0))  # Jan 10th, 2022
        self.assertEqual(out["years_shown"], 4)

    def test_months_without_trades_keep_the_previous_close(self):
        c = _db({"2024-01-31": 100.0, "2024-04-30": 120.0})
        y = seasonality.seasonality(c, "SEAS", years=1)["years"][0]
        self.assertEqual(y["cumulative_pct"][:4], [0.0, 0.0, 0.0, 20.0])
        self.assertEqual(y["monthly_pct"][1:4], [0.0, 0.0, 20.0])

    def test_errors(self):
        with self.assertRaises(analysis.UnknownSymbol):
            seasonality.seasonality(self.c, "NOSUCH")
        with self.assertRaises(market.NoMarketData):
            seasonality.seasonality(self.c, "EMPTY")
        with self.assertRaises(ValueError):
            seasonality.seasonality(self.c, "SEAS", years=0)


if __name__ == "__main__":
    unittest.main()
