"""Core domain tests. Run: PYTHONPATH=core python -m unittest discover -s tests -v   (pytest also works)."""

import sqlite3
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from dse_core.config import get_config
from dse_core.db import get_connection, init_db
from dse_core.db import repository as repo
from dse_core.db.validation import Bar, validate_bar
from dse_core.engine import analyze_symbol
from dse_core.features import build_features
from dse_core.fibonacci import fib_levels, zone_hit
from dse_core.indicators import bollinger, compute_indicators, ema, macd, mfi, rsi, sma
from dse_core.labels import make_labels
from dse_core.portfolio import _cap_weights, plan
from dse_core.resample import resample_ohlcv
from dse_core.scoring import classify
from dse_core.structure import find_swings, swing_level_series

CFG = get_config()


FIXTURE = Path(__file__).parent / "fixtures" / "dse_sample.csv"  # real DSE bars (from dse_data.csv)


def daily(symbol="GP", n=600):
    df = pd.read_csv(FIXTURE)
    df = df[df["Scrip"] == symbol].tail(n)
    return pd.DataFrame(
        {
            "datetime": df["Date"],
            "open": df["Open"],
            "high": df[["Open", "High", "Low", "Close"]].max(axis=1),
            "low": df[["Open", "High", "Low", "Close"]].min(axis=1),
            "close": df["Close"],
            "volume": df["Volume"].astype(float),
        }
    ).reset_index(drop=True)


class IndicatorTests(unittest.TestCase):
    def test_rsi_bounds_and_extremes(self):
        up = pd.Series(np.arange(1, 60, dtype=float))
        self.assertAlmostEqual(rsi(up).iloc[-1], 100.0)
        down = pd.Series(np.arange(60, 1, -1, dtype=float))
        self.assertAlmostEqual(rsi(down).iloc[-1], 0.0, places=6)
        r = rsi(daily()["close"]).dropna()
        self.assertTrue(((r >= 0) & (r <= 100)).all())

    def test_macd_hist_is_line_minus_signal(self):
        m = macd(daily()["close"]).dropna()
        np.testing.assert_allclose(m["macd_hist"], m["macd"] - m["macd_signal"])

    def test_mfi_bounds(self):
        d = daily()
        m = mfi(d["high"], d["low"], d["close"], d["volume"]).dropna()
        self.assertTrue(((m >= 0) & (m <= 100)).all())

    def test_moving_averages_and_bollinger(self):
        c = daily()["close"]
        self.assertAlmostEqual(sma(c, 10).iloc[-1], c.tail(10).mean())
        self.assertTrue(sma(c, 10).iloc[:9].isna().all())
        np.testing.assert_allclose(ema(c, 20), compute_indicators(daily(), CFG)["ema20"])  # the engine uses the same EMA
        bb = bollinger(c, 20, 2.0)
        np.testing.assert_allclose(bb["bb_middle"].dropna(), sma(c, 20).dropna())
        last = c.tail(20)
        self.assertAlmostEqual(bb["bb_upper"].iloc[-1] - bb["bb_lower"].iloc[-1], 4 * last.std(ddof=0))
        flat = bollinger(pd.Series(np.full(30, 5.0)), 20)
        self.assertEqual((flat["bb_upper"].iloc[-1], flat["bb_lower"].iloc[-1]), (5.0, 5.0))


class StructureTests(unittest.TestCase):
    def test_swing_confirmation_lag(self):
        d = daily()
        sw = find_swings(d, 5)
        self.assertTrue((sw["confirmed_idx"] == sw["idx"] + 5).all())

    def test_known_swing_low(self):
        lows = [10, 9, 8, 7, 6, 5, 6, 7, 8, 9, 10, 11]
        df = pd.DataFrame(
            {
                "datetime": [f"2025-01-{i+1:02d}" for i in range(12)],
                "open": [x + 1 for x in lows],
                "high": [x + 2 for x in lows],
                "low": lows,
                "close": [x + 1 for x in lows],
                "volume": [1] * 12,
            }
        )
        sw = find_swings(df, 5)
        row = sw[sw["swing_type"] == "swing_low"].iloc[0]
        self.assertEqual((row["idx"], row["price"]), (5, 5.0))

    def test_levels_unknown_before_confirmation(self):
        d = daily()
        sw = find_swings(d, 5)
        lv = swing_level_series(d, sw)
        first = sw.iloc[0]
        self.assertTrue(np.isnan(lv.loc[first["confirmed_idx"] - 1, ["last_low", "last_high"]]).all())


class CausalityTests(unittest.TestCase):
    """The value of every feature at bar t must not change when future bars are removed."""

    def test_features_do_not_look_ahead(self):
        d = daily(n=400)
        full = build_features(d, CFG)
        for cut in (200, 300, 350):
            part = build_features(d.iloc[:cut].reset_index(drop=True), CFG)
            pd.testing.assert_series_equal(full.iloc[cut - 1].astype(float), part.iloc[cut - 1].astype(float), check_names=False, rtol=1e-9)

    def test_labels_use_future_only_and_end_is_nan(self):
        d = daily(n=200)
        lab = make_labels(d)
        self.assertTrue(lab["success"].iloc[-10:].isna().all())
        self.assertTrue(lab["success"].iloc[60:150].notna().all())


class FibTests(unittest.TestCase):
    def test_up_leg_levels(self):
        lv = fib_levels(100, 200, "up", [0.5, 0.618], [1.618])
        by = {(x["kind"], x["ratio"]): x["price"] for x in lv}
        self.assertAlmostEqual(by[("retracement", 0.5)], 150)
        self.assertAlmostEqual(by[("retracement", 0.618)], 138.2)
        self.assertAlmostEqual(by[("extension", 1.618)], 261.8)

    def test_zone_hit(self):
        lv = fib_levels(100, 200, "up", [0.382, 0.5], [])
        self.assertEqual(zone_hit(150.5, lv, 1.0)["ratio"], 0.5)
        self.assertIsNone(zone_hit(170, lv, 1.0))


class ScoringAndEngineTests(unittest.TestCase):
    def test_classify(self):
        th = CFG["action_thresholds"]
        self.assertEqual([classify(x, th) for x in (80, 55, 40, 20)], ["Buy", "Watchlist", "Hold", "Sell"])

    def test_engine_output_contract(self):
        d = daily(n=900)  # 900 trading days ~ 42 months, above the 30-bar Monthly minimum
        frames = {"D": d, "W": resample_ohlcv(d, "W"), "M": resample_ohlcv(d, "M")}
        r = analyze_symbol(frames, CFG)
        self.assertIn(r["action"], ("Buy", "Sell", "Hold", "Watchlist"))
        p = r["plan"]
        self.assertLess(p["stop_loss"], p["entry"])
        self.assertGreater(p["targets"][0], p["entry"])
        self.assertLessEqual(p["position_size"] * p["entry"], 1_000_000 * 0.15 + p["entry"])
        self.assertTrue(0 <= r["confidence"] <= 100 and 0 <= p["risk_score"] <= 100)
        self.assertEqual(set(r["alignment"]), {"M", "W", "D"})

    def test_ai_adjusts_confidence_within_clip(self):
        d = daily()
        frames = {"D": d, "W": resample_ohlcv(d, "W"), "M": resample_ohlcv(d, "M")}
        base = analyze_symbol(frames, CFG)
        ai = {"p_success": 0.9, "p_stop": 0.1, "base_rate": 0.3, "trusted_success": True, "trusted_stop": True}
        hi = analyze_symbol(frames, CFG, predictor=lambda f: ai)
        self.assertLessEqual(hi["confidence"], min(100, base["confidence"] * 1.3) + 0.11)
        self.assertEqual(hi["ai"]["p_success"], 0.9)

    def test_untrusted_model_never_changes_signal(self):
        d = daily(n=900)
        frames = {"D": d, "W": resample_ohlcv(d, "W"), "M": resample_ohlcv(d, "M")}
        base = analyze_symbol(frames, CFG)
        ai = {"p_success": 0.95, "p_stop": 0.9, "base_rate": 0.3, "trusted_success": False, "trusted_stop": False}
        out = analyze_symbol(frames, CFG, predictor=lambda f: ai)
        self.assertEqual((out["confidence"], out["plan"]["risk_score"]), (base["confidence"], base["plan"]["risk_score"]))
        self.assertEqual(out["ai"]["p_success"], 0.95)  # still reported for transparency

    def test_engine_rejects_too_little_data(self):
        with self.assertRaises(ValueError):
            analyze_symbol({"D": daily(n=50)}, CFG)


class ResampleTests(unittest.TestCase):
    def test_weekly_and_monthly_aggregation(self):
        d = daily(n=300)
        w, m = resample_ohlcv(d, "W"), resample_ohlcv(d, "M")
        self.assertAlmostEqual(w["volume"].sum(), d["volume"].sum())
        self.assertEqual(m["high"].max(), d["high"].max())
        self.assertTrue((w["high"] >= w["low"]).all())


class PortfolioTests(unittest.TestCase):
    def sig(self, sym, sector, conf, score=70, risk=20, entry=100.0):
        return {
            "symbol": sym,
            "sector": sector,
            "action": "Buy",
            "confidence": conf,
            "score": score,
            "risk_score": risk,
            "entry": entry,
            "stop_loss": entry * 0.95,
            "targets": [entry * 1.1, entry * 1.2],
        }

    def test_weights_respect_cap(self):
        w = _cap_weights([90, 10, 10, 10, 10, 10, 10, 10], 0.15)
        self.assertTrue(all(x <= 0.15 + 1e-9 for x in w))

    def test_plan_constraints_and_cash(self):
        sigs = [self.sig(f"S{i}", f"Sec{i % 3}", 60 + i) for i in range(12)]
        p = plan(sigs, 1_000_000, CFG)
        self.assertLessEqual(len(p["allocations"]), CFG["portfolio"]["max_holdings"])
        self.assertTrue(all(a["weight_pct"] <= CFG["portfolio"]["max_position_pct"] + 1e-6 for a in p["allocations"]))
        self.assertGreaterEqual(p["cash"], 0)
        self.assertTrue(any(a["type"] == "max_holdings" for a in p["alerts"]))

    def test_no_buy_signals_means_cash(self):
        s = self.sig("A", "x", 50)
        s["action"] = "Hold"
        p = plan([s], 500_000, CFG)
        self.assertEqual(p["cash"], 500_000)
        self.assertEqual(p["alerts"][0]["type"], "no_candidates")


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.c = get_connection(":memory:")
        init_db(self.c)
        repo.upsert_ticker(self.c, "AAA", "A Ltd", "Bank")

    def bar(self, **kw):
        base = dict(symbol="AAA", timeframe="D", datetime="2025-01-05", open=10, high=11, low=9.5, close=10.5, volume=1000, source="t")
        base.update(kw)
        return Bar(**base)

    def test_all_13_required_tables(self):
        names = {r[0] for r in self.c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        required = {
            "tickers",
            "ohlcv",
            "indicator_rsi",
            "indicator_macd",
            "indicator_money_flow",
            "indicator_volume",
            "market_structure",
            "fibonacci_levels",
            "trading_model_signals",
            "modern_model_outputs",
            "final_signals",
            "portfolio",
            "audit_log",
        }
        self.assertTrue(required <= names)

    def test_constraints(self):
        repo.upsert_ohlcv(self.c, [self.bar()])
        with self.assertRaises(sqlite3.IntegrityError):
            self.c.execute(
                "INSERT INTO ohlcv (symbol,timeframe,datetime,open,high,low,close,volume,source) VALUES ('AAA','D','2025-01-05',10,11,9,10,1,'t')"
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.c.execute(
                "INSERT INTO ohlcv (symbol,timeframe,datetime,open,high,low,close,volume,source) VALUES ('AAA','D','2025-01-06',10,9,8,10,1,'t')"
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.c.execute(
                "INSERT INTO ohlcv (symbol,timeframe,datetime,open,high,low,close,volume,source) VALUES ('NOPE','D','2025-01-06',10,11,9,10,1,'t')"
            )

    def test_upsert_keeps_indicator_rows(self):
        repo.upsert_ohlcv(self.c, [self.bar()])
        self.c.execute("INSERT INTO indicator_rsi (symbol,timeframe,datetime,rsi) VALUES ('AAA','D','2025-01-05',55)")
        repo.upsert_ohlcv(self.c, [self.bar(close=10.8, high=11.2)])
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM indicator_rsi").fetchone()[0], 1)

    def test_validation_rejects_and_audits(self):
        self.assertEqual(validate_bar(self.bar(high=9, low=10)), "high_below_low")
        self.assertEqual(validate_bar(self.bar(volume=-1)), "negative_volume")
        w, r = repo.upsert_ohlcv(self.c, [self.bar(), self.bar(datetime="2025-01-06", volume=-5)])
        self.assertEqual((w, r), (1, 1))
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM audit_log WHERE event_type='validation_reject'").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
