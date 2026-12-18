"""Chart specs for the TradingView Lightweight Charts component (frontend/tv_charts.py, no Streamlit needed)."""

import importlib.util
import unittest
from pathlib import Path

# Loaded by path: putting frontend/ on sys.path would let its app.py shadow the backend's `app` package.
_spec = importlib.util.spec_from_file_location("tv_charts", Path(__file__).resolve().parents[1] / "frontend" / "tv_charts.py")
tv = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tv)


def candles(dates, start=10.0):
    n = len(dates)
    close = [start + i for i in range(n)]
    return {
        "datetime": dates,
        "open": [c - 0.5 for c in close],
        "high": [c + 1 for c in close],
        "low": [c - 1 for c in close],
        "close": close,
        "volume": [1000 + i for i in range(n)],
    }


def times(series):
    return [p["time"] for p in series["data"]]


def by_name(spec, name):
    return next(s for s in spec["series"] if s["name"] == name)


class TimeTests(unittest.TestCase):
    def test_daily_stamps_become_dates(self):
        self.assertEqual(tv.to_time("2024-01-07 00:00:00", False), "2024-01-07")
        self.assertEqual(tv.to_time("2024-01-07T00:00:00", False), "2024-01-07")
        self.assertFalse(tv.is_intraday(["2024-01-07", "2024-01-08 00:00:00"]))

    def test_intraday_stamps_become_epoch_seconds(self):
        self.assertTrue(tv.is_intraday(["2024-01-07 10:00:00", "2024-01-07 11:00:00"]))
        self.assertEqual(tv.to_time("1970-01-02 01:00:00", True), 90000)

    def test_bars_sorted_deduplicated_and_complete(self):
        c = candles(["2024-01-09", "2024-01-07", "2024-01-08 00:00:00", "2024-01-08"])
        c["open"][1] = None  # an incomplete bar is dropped
        bars = tv.Bars(c)
        self.assertEqual(bars.times, ["2024-01-08", "2024-01-09"])
        self.assertEqual(bars.pos, [3, 0])  # the later duplicate wins
        self.assertEqual([p["close"] for p in bars.candles()], [13.0, 10.0])

    def test_lines_skip_warmup_and_nan(self):
        bars = tv.Bars(candles(["2024-01-07", "2024-01-08", "2024-01-09"]))
        self.assertEqual(bars.line([None, float("nan"), 5.0]), [{"time": "2024-01-09", "value": 5.0}])

    def test_snap_to_next_session(self):
        bars = tv.Bars(candles(["2024-01-07", "2024-01-08", "2024-01-11"]))
        self.assertEqual(bars.snap("2024-01-09"), "2024-01-11")
        self.assertEqual(bars.snap("2030-01-01"), "2024-01-11")
        self.assertIsNone(bars.index("2024-01-09"))


class HomeChartTests(unittest.TestCase):
    def chart(self):
        dates = [f"2024-01-0{d} 00:00:00" for d in range(1, 8)]
        ind = {k: [None] + [50.0 + i for i in range(6)] for k in ("rsi", "macd", "macd_signal", "macd_hist", "mfi", "ema20", "ema50")}
        ind["macd_hist"] = [None, -1.0, 1.0, -1.0, 1.0, -1.0, 1.0]
        swings = [
            {"datetime": "2024-01-03T00:00:00", "type": "swing_low", "price": 11.0, "classification": "HL"},
            {"datetime": "2023-12-01", "type": "swing_high", "price": 20.0, "classification": "HH"},  # outside the window
        ]
        return {"timeframe": "D", "candles": candles(dates), "indicators": ind, "swings": swings}

    def test_panes_and_ascending_dates(self):
        spec = tv.price_chart(self.chart(), None, None, False, "GP")
        self.assertEqual([p["title"] for p in spec["panes"]], ["", "RSI 14", "MACD", "MFI"])
        self.assertEqual(spec["height"], sum(p["height"] for p in spec["panes"]))
        for s in spec["series"]:
            t = times(s)
            self.assertEqual(t, sorted(set(t)), s["name"])
        self.assertEqual(times(by_name(spec, "GP"))[0], "2024-01-01")
        self.assertEqual(by_name(spec, "MFI")["pane"], 3)

    def test_swings_match_candle_times(self):
        """The old Plotly category axis appended swing stamps it did not know to the end of the axis."""
        spec = tv.price_chart(self.chart(), None, None, False, "GP")
        marks = by_name(spec, "GP")["markers"]
        self.assertEqual([(m["time"], m["shape"]) for m in marks], [("2024-01-03", "arrowUp")])

    def test_fib_and_plan_price_lines(self):
        fib = {"levels": [{"kind": "retracement", "ratio": 0.618, "price": 12.0}], "zone": {"ratio": 0.618}}
        plan = {"entry": 15.0, "stop_loss": 11.0, "targets": [18.0, 21.0]}
        lines = by_name(tv.price_chart(self.chart(), fib, plan, True, "GP"), "GP")["priceLines"]
        self.assertEqual([pl["title"] for pl in lines], ["fib 0.618", "Stop", "Target 1", "Target 2"])
        self.assertEqual(lines[0]["lineWidth"], 2)  # the active retracement zone is thicker
        hidden = by_name(tv.price_chart(self.chart(), fib, plan, False, "GP"), "GP")["priceLines"]
        self.assertEqual([pl["title"] for pl in hidden], ["fib 0.618"])

    def test_macd_histogram_colours(self):
        hist = by_name(tv.price_chart(self.chart(), None, None, False), "MACD hist")["data"]
        self.assertEqual([p["color"] for p in hist[:2]], [tv.DOWN_FADED, tv.UP_FADED])


class InteractiveChartTests(unittest.TestCase):
    def response(self, tf="D"):
        dates = ["2024-01-07", "2024-01-08", "2024-01-09", "2024-01-10", "2024-01-11", "2024-01-14"]
        n = len(dates)
        vals = [float(i) for i in range(n)]
        return {
            "symbol": "GP",
            "timeframe": tf,
            "bars": n,
            "candles": candles(dates),
            "overlays": {"sma50": vals, "ema20": vals, "bb_upper": vals, "bb_middle": vals, "bb_lower": vals},
            "panels": {"volume_ma": vals, "rsi": vals, "macd": vals, "macd_signal": vals, "macd_hist": vals},
            "params": {"rsi": {"period": 14, "oversold": 30, "overbought": 70}, "bollinger": {"period": 20, "std": 2.0}, "volume_ma": 20},
            "swings": [{"datetime": "2024-01-09", "type": "swing_high", "price": 13.0, "classification": "LH"}],
            "signals": [{"bar": "2024-01-10", "datetime": "2024-01-10", "action": "Buy", "score": 71.0, "confidence": 64.0}],
            "engine": {
                "fibonacci": {
                    "anchor": {"direction": "up", "low": 9.0, "high": 15.0, "low_date": "2024-01-07", "high_date": "2024-01-12"},
                    "zone": None,
                    "levels": [{"kind": "retracement", "ratio": 0.5, "price": 12.0}],
                },
                "plan": {"entry": 15.0, "stop_loss": 13.0, "targets": [17.0]},
                "signal": {"action": "Buy", "score": 71.0},
            },
        }

    def test_layers_follow_show(self):
        d = self.response()
        spec = tv.interactive_chart(d, {"ema", "volume", "rsi"})
        names = [s["name"] for s in spec["series"]]
        self.assertEqual(names, ["GP", "Volume", "Vol MA20", "EMA20", "RSI 14"])
        self.assertEqual([p["title"] for p in spec["panes"]], ["", "RSI 14"])
        self.assertEqual(spec["ranges"][-1], ["All", None])
        full = tv.interactive_chart(d, {"sma", "ema", "bollinger", "volume", "rsi", "macd", "swings", "fibonacci", "signals", "plan"})
        self.assertEqual(len(full["panes"]), 3)
        self.assertEqual(by_name(full, "MACD")["pane"], 2)

    def test_engine_layers(self):
        spec = tv.interactive_chart(self.response(), {"swings", "fibonacci", "signals", "plan"}, hlines=[14.5])
        gp = by_name(spec, "GP")
        self.assertEqual([pl["title"] for pl in gp["priceLines"]], ["fib 0.5", "Entry", "Stop", "Target 1", "14.50"])
        self.assertEqual({m["time"] for m in gp["markers"]}, {"2024-01-09", "2024-01-10", "2024-01-14"})
        self.assertIn("score 71.0", spec["info"]["2024-01-10"][0])
        # the leg's high falls on a closed day: it snaps to the next session
        self.assertEqual(times(by_name(spec, "Fibonacci leg")), ["2024-01-07", "2024-01-14"])

    def test_trendline_snaps_and_sorts(self):
        trend = {"x0": "2024-01-12", "y0": 15.0, "x1": "2024-01-08", "y1": 11.0}
        line = by_name(tv.interactive_chart(self.response(), set(), trendline=trend), "Trendline")
        self.assertEqual(line["data"], [{"time": "2024-01-08", "value": 11.0}, {"time": "2024-01-14", "value": 15.0}])

    def test_weekly_ranges(self):
        self.assertEqual(tv.interactive_chart(self.response("W"), set())["ranges"], tv.RANGES["W"])

    def test_event_markers(self):
        d = self.response()
        spec = tv.interactive_chart(d, {"volume", "ema"})
        events = [
            {
                "event_type": "dividend",
                "published_date": "2024-01-12",
                "title": "Cash dividend 20%",
                "sentiment_label": "positive",
                "car_5": 1.25,
            },
            {"event_type": "earnings", "published_date": "2023-01-01", "title": "Too old", "sentiment_label": None},
        ]
        tv.add_event_markers(spec, d, events, {"dividend": "Dividend declaration"})
        marks = by_name(spec, "GP")["markers"]
        self.assertEqual([(m["time"], m["text"], m["color"]) for m in marks], [("2024-01-14", "D", tv.UP)])
        self.assertEqual(spec["info"]["2024-01-14"], ["Dividend declaration: Cash dividend 20% (positive) · 5-day abnormal +1.25%"])


if __name__ == "__main__":
    unittest.main()
