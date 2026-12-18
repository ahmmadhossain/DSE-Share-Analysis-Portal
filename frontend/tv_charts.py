"""Price charts drawn with TradingView Lightweight Charts (see frontend/lwchart).

Each builder returns a plain dict, the chart "spec", that lwchart.render() hands to the browser:

    {"height": px, "panes": [{"height": px, "title": str}], "intraday": bool, "revision": str,
     "ranges": [[label, days | "ytd" | None]], "series": [...], "info": {time: [text, ...]}}

Every series is {"type": "candlestick" | "line" | "histogram", "pane": int, "name": str, "data": [...],
"options": {...}, "markers": [...], "priceLines": [...]}. Two option keys are ours, not the library's: "scale" sets
the margins of the series' price scale, "legend": False keeps it out of the crosshair legend. Times are "YYYY-MM-DD" for end-of-day bars and epoch
seconds for intraday ones, always strictly ascending: the chart refuses data out of order. This module has no
Streamlit or Plotly import, so it is unit-tested in the backend test environment.
"""

from __future__ import annotations

import bisect
import calendar
from datetime import datetime

UP, DOWN, NEUTRAL = "#26A69A", "#EF5350", "#8A94A6"
UP_FADED, DOWN_FADED = "rgba(38,166,154,0.45)", "rgba(239,83,80,0.45)"
OVERLAY_COLORS = ["#F0B90B", "#2962FF", "#AB47BC", "#00BCD4", "#EC407A", "#9E9E9E"]
FIB_COLOR, DRAW_COLOR, BAND_COLOR = "#C9A227", "#2962FF", "#7E8FB4"
SOLID, DOTTED, DASHED = 0, 1, 2  # LineStyle values of the chart library

# Range buttons per timeframe: label -> calendar days back from the last bar ("ytd" = since 1 January, None = all).
RANGES = {
    "H": [["1W", 7], ["1M", 30], ["All", None]],
    "D": [["1M", 30], ["3M", 91], ["6M", 182], ["YTD", "ytd"], ["1Y", 365], ["All", None]],
    "W": [["6M", 182], ["1Y", 365], ["3Y", 1096], ["All", None]],
    "M": [["3Y", 1096], ["5Y", 1827], ["10Y", 3653], ["All", None]],
}


# ------------------------------------------------------------------------------------------------- time handling
def is_intraday(stamps) -> bool:
    """True when any bar carries a time of day (hourly data); daily/weekly/monthly stamps are dates or midnight."""
    return any(len(str(s)) > 10 and str(s)[11:19] not in ("", "00:00:00", "00:00") for s in stamps)


def to_time(stamp, intraday: bool):
    """'2024-01-07', '2024-01-07 00:00:00' or '2024-01-07T00:00:00' -> '2024-01-07'. Intraday stamps become epoch
    seconds read as UTC, so the chart (which shows UTC) prints the Dhaka wall-clock time stored in the database."""
    s = str(stamp).replace("T", " ")
    if not intraday:
        return s[:10]
    dt = datetime.fromisoformat(s[:19]) if len(s) > 10 else datetime.fromisoformat(s[:10])
    return calendar.timegm(dt.timetuple())


class Bars:
    """The candles of one chart, cleaned: sorted by time, one bar per time (the last wins), bars without a full
    OHLC dropped. `pos` maps each kept bar back to its index in the API's arrays, so indicator arrays line up."""

    def __init__(self, candles: dict):
        stamps = candles["datetime"]
        self.intraday = is_intraday(stamps)
        by_time: dict = {}
        for i, st in enumerate(stamps):
            o, h, lo, c = (candles[k][i] for k in ("open", "high", "low", "close"))
            if None in (o, h, lo, c):
                continue
            by_time[to_time(st, self.intraday)] = i
        self.times = sorted(by_time)
        self.pos = [by_time[t] for t in self.times]
        self.c = candles

    def __len__(self) -> int:
        return len(self.times)

    def candles(self) -> list[dict]:
        c = self.c
        return [
            {"time": t, "open": c["open"][i], "high": c["high"][i], "low": c["low"][i], "close": c["close"][i]}
            for t, i in zip(self.times, self.pos)
        ]

    def line(self, values) -> list[dict]:
        """Indicator values aligned with the candles; warm-up gaps (None/NaN) are left out."""
        return [{"time": t, "value": values[i]} for t, i in zip(self.times, self.pos) if _num(values[i])]

    def volume(self, faded: bool = True) -> list[dict]:
        c, up, down = self.c, (UP_FADED if faded else UP), (DOWN_FADED if faded else DOWN)
        return [
            {"time": t, "value": c["volume"][i] or 0, "color": up if (c["close"][i] or 0) >= (c["open"][i] or 0) else down}
            for t, i in zip(self.times, self.pos)
        ]

    def snap(self, stamp):
        """The bar at or after `stamp` (the next session for a date the market was shut), else the last bar."""
        if not self.times:
            return None
        k = bisect.bisect_left(self.times, to_time(stamp, self.intraday))
        return self.times[min(k, len(self.times) - 1)]

    def index(self, stamp) -> int | None:
        """Position in the API's arrays of the bar at exactly `stamp`, or None."""
        t = to_time(stamp, self.intraday)
        k = bisect.bisect_left(self.times, t)
        return self.pos[k] if k < len(self.times) and self.times[k] == t else None


def _num(v) -> bool:
    return v is not None and v == v  # NaN != NaN


# --------------------------------------------------------------------------------------------- spec building blocks
def _spec(bars: Bars, timeframe: str, panes: list[tuple[int, str]], revision: str) -> dict:
    return {
        "height": sum(h for h, _ in panes),
        "panes": [{"height": h, "title": t} for h, t in panes],
        "intraday": bars.intraday,
        "revision": revision,
        "ranges": RANGES.get(timeframe, RANGES["D"]),
        "series": [],
        "info": {},
    }


def _series(kind: str, name: str, data: list[dict], pane: int = 0, **options) -> dict:
    return {"type": kind, "name": name, "pane": pane, "data": data, "options": options, "markers": [], "priceLines": []}


def _line(name: str, data: list[dict], color: str, pane: int = 0, width: int = 1, style: int = SOLID, **extra) -> dict:
    opts = dict(color=color, lineWidth=width, lineStyle=style, priceLineVisible=False, lastValueVisible=False)
    return _series("line", name, data, pane, **{**opts, **extra})


def _price_line(price, title: str, color: str, style: int = SOLID, width: int = 1, axis_label: bool = True) -> dict:
    return {"price": price, "title": title, "color": color, "lineStyle": style, "lineWidth": width, "axisLabelVisible": axis_label}


def _candles(bars: Bars, name: str) -> dict:
    return _series(
        "candlestick",
        name,
        bars.candles(),
        upColor=UP,
        downColor=DOWN,
        borderUpColor=UP,
        borderDownColor=DOWN,
        wickUpColor=UP,
        wickDownColor=DOWN,
    )


def _volume_overlay(bars: Bars, ma: list | None = None, ma_name: str = "Vol MA") -> list[dict]:
    """Volume as faded bars along the bottom fifth of the price pane, on its own hidden scale (TradingView style)."""
    margins = {"top": 0.8, "bottom": 0}
    out = [
        _series(
            "histogram",
            "Volume",
            bars.volume(),
            priceScaleId="volume",
            priceFormat={"type": "volume"},
            lastValueVisible=False,
            scale=margins,
        )
    ]
    if ma is not None:
        out.append(_line(ma_name, bars.line(ma), "#5B9CF6", priceScaleId="volume", scale=margins))
    return out


def _bands(lo: float, hi: float) -> list[dict]:
    return [_price_line(v, "", NEUTRAL, DASHED, 1, False) for v in (lo, hi)]


def _info(spec: dict, time, text: str) -> None:
    spec["info"].setdefault(str(time), []).append(text)


def _swing_markers(bars: Bars, swings: list[dict], with_class: bool) -> list[dict]:
    out = []
    for s in swings:
        t = to_time(s["datetime"], bars.intraday)
        if bars.index(s["datetime"]) is None:
            continue
        low = s["type"] == "swing_low"
        out.append(
            {
                "time": t,
                "position": "belowBar" if low else "aboveBar",
                "shape": "arrowUp" if low else "arrowDown",
                "color": UP if low else DOWN,
                "text": (s.get("classification") or "") if with_class else "",
                "size": 0.6,
            }
        )
    return out


def _fib_lines(fib: dict) -> list[dict]:
    out = []
    zone = fib.get("zone")
    for lv in fib.get("levels") or []:
        in_zone = bool(zone) and zone.get("ratio") == lv["ratio"] and lv["kind"] == "retracement"
        title = f"{'ext' if lv['kind'] == 'extension' else 'fib'} {lv['ratio']}"
        out.append(_price_line(lv["price"], title, FIB_COLOR, DOTTED, 2 if in_zone else 1, in_zone))
    return out


def _plan_lines(plan: dict, with_entry: bool = True) -> list[dict]:
    out = []
    if with_entry and plan.get("entry") is not None:
        out.append(_price_line(plan["entry"], "Entry", NEUTRAL, DASHED, 1))
    if plan.get("stop_loss") is not None:
        out.append(_price_line(plan["stop_loss"], "Stop", DOWN, SOLID, 2))
    out += [_price_line(t, f"Target {i}", UP, SOLID, 2) for i, t in enumerate(plan.get("targets") or [], 1) if t is not None]
    return out


def _macd(bars: Bars, hist, macd, signal, pane: int) -> list[dict]:
    hist_data = [{**p, "color": UP_FADED if p["value"] >= 0 else DOWN_FADED} for p in bars.line(hist)]
    return [
        _series("histogram", "MACD hist", hist_data, pane, priceLineVisible=False, lastValueVisible=False, legend=False),
        _line("MACD", bars.line(macd), "#2962FF", pane, 1),
        _line("Signal", bars.line(signal), "#FF9800", pane, 1),
    ]


# --------------------------------------------------------------------------------------------- analysis (home) page
def price_chart(chart: dict, fib: dict | None, plan: dict | None, show_plan: bool, symbol: str = "") -> dict:
    """The home page chart: candles, EMA 20/50, volume, swing points, Fibonacci and the plan, then RSI, MACD and MFI.
    `chart` is the "chart" block of GET /api/v1/analysis/{symbol}."""
    c, ind = chart["candles"], chart["indicators"]
    bars = Bars(c)
    tf = chart.get("timeframe", "D")
    spec = _spec(bars, tf, [(430, ""), (110, "RSI 14"), (120, "MACD"), (110, "MFI")], f"home-{symbol}-{tf}")
    candles = _candles(bars, symbol or "Price")
    candles["markers"] = _swing_markers(bars, chart.get("swings") or [], with_class=False)
    if fib and fib.get("levels"):
        candles["priceLines"] += _fib_lines(fib)
    if show_plan and plan:
        candles["priceLines"] += _plan_lines(plan, with_entry=False)
    spec["series"] += [candles, *_volume_overlay(bars)]
    spec["series"] += [
        _line("EMA 20", bars.line(ind["ema20"]), OVERLAY_COLORS[0]),
        _line("EMA 50", bars.line(ind["ema50"]), OVERLAY_COLORS[1]),
    ]
    rsi = _line("RSI", bars.line(ind["rsi"]), "#AB47BC", 1, lastValueVisible=True)
    rsi["priceLines"] = _bands(30, 70)
    spec["series"].append(rsi)
    spec["series"] += _macd(bars, ind["macd_hist"], ind["macd"], ind["macd_signal"], 2)
    mfi = _line("MFI", bars.line(ind["mfi"]), "#26A69A", 3, lastValueVisible=True)
    mfi["priceLines"] = _bands(40, 60)
    spec["series"].append(mfi)
    return spec


# --------------------------------------------------------------------------------------------- interactive chart page
SIGNAL_MARKS = {"Buy": ("arrowUp", "belowBar", UP), "Sell": ("arrowDown", "aboveBar", DOWN), "Watchlist": ("circle", "belowBar", "#F0B90B")}


def interactive_chart(d: dict, show: set[str], hlines: list[float] | None = None, trendline: dict | None = None) -> dict:
    """Candles with optional overlays (sma*/ema*/bollinger, swings, fibonacci, signals, plan) and panels (volume, rsi,
    macd). `d` is the GET /api/v1/chart/{symbol} response; `show` holds the names of the layers to draw."""
    c, ov, pn, params = d["candles"], d["overlays"], d["panels"], d.get("params") or {}
    bars = Bars(c)
    lower = [p for p in ("rsi", "macd") if p in show]
    rsi_p = params.get("rsi") or {"period": 14, "oversold": 30, "overbought": 70}
    titles = {"rsi": f"RSI {rsi_p.get('period', 14)}", "macd": "MACD"}
    panes = [(500, "")] + [(130, titles[p]) for p in lower]
    spec = _spec(bars, d["timeframe"], panes, f"{d['symbol']}-{d['timeframe']}-{d['bars']}")
    candles = _candles(bars, d["symbol"])
    spec["series"].append(candles)

    if "volume" in show:
        vol_ma = params.get("volume_ma")
        spec["series"] += _volume_overlay(bars, pn.get("volume_ma"), f"Vol MA{vol_ma}" if vol_ma else "Vol MA")

    avgs = [k for k in ov if k.startswith(("sma", "ema")) and k[:3] in show]
    for i, key in enumerate(avgs):
        spec["series"].append(_line(key.upper(), bars.line(ov[key]), OVERLAY_COLORS[i % len(OVERLAY_COLORS)], width=2))
    if "bollinger" in show:
        bb = params.get("bollinger") or {}
        tag = f" ({bb['period']}, {bb['std']})" if bb else ""
        spec["series"] += [
            _line(f"BB upper{tag}", bars.line(ov["bb_upper"]), BAND_COLOR),
            _line("BB middle", bars.line(ov["bb_middle"]), BAND_COLOR, style=DOTTED),
            _line("BB lower", bars.line(ov["bb_lower"]), BAND_COLOR),
        ]

    if "swings" in show and d.get("swings"):
        candles["markers"] += _swing_markers(bars, d["swings"], with_class=True)

    eng = d.get("engine") or {}
    fib = eng.get("fibonacci")
    if "fibonacci" in show and fib:
        candles["priceLines"] += _fib_lines(fib)
        a = fib.get("anchor") or {}
        ends = (a.get("low_date"), a.get("high_date")) if a.get("direction") == "up" else (a.get("high_date"), a.get("low_date"))
        prices = (a.get("low"), a.get("high")) if a.get("direction") == "up" else (a.get("high"), a.get("low"))
        if bars.times and None not in ends and to_time(min(ends), bars.intraday) >= bars.times[0]:
            leg = sorted(zip((bars.snap(e) for e in ends), prices), key=lambda p: p[0])
            if leg[0][0] != leg[1][0]:
                spec["series"].append(
                    _line("Fibonacci leg", [{"time": t, "value": v} for t, v in leg], FIB_COLOR, style=DASHED, legend=False)
                )

    if "signals" in show and d.get("signals"):
        for s in d["signals"]:
            mark = SIGNAL_MARKS.get(s["action"])
            if not mark or bars.index(s["bar"]) is None:
                continue
            t = to_time(s["bar"], bars.intraday)
            shape, position, color = mark
            candles["markers"].append({"time": t, "position": position, "shape": shape, "color": color, "text": s["action"][0], "size": 1})
            conf = f" · conf {s['confidence']:.0f}%" if s.get("confidence") is not None else ""
            _info(spec, t, f"{s['action']} signal on {s['datetime']} · score {s['score']:.1f}{conf}")

    plan, sig = eng.get("plan"), eng.get("signal")
    if "plan" in show and plan and sig and bars.times:
        candles["priceLines"] += _plan_lines(plan)
        last = bars.times[-1]
        candles["markers"].append(
            {
                "time": last,
                "position": "aboveBar",
                "shape": "arrowDown",
                "color": "#F0B90B",
                "text": f"{sig['action']} · {sig['score']:.0f}",
            }
        )

    for y in hlines or []:
        candles["priceLines"].append(_price_line(y, f"{y:,.2f}", DRAW_COLOR, SOLID, 1))
    if trendline and bars.times:
        pts = sorted([(bars.snap(trendline["x0"]), trendline["y0"]), (bars.snap(trendline["x1"]), trendline["y1"])], key=lambda p: p[0])
        if pts[0][0] != pts[1][0]:
            spec["series"].append(_line("Trendline", [{"time": t, "value": v} for t, v in pts], DRAW_COLOR, width=2, legend=False))

    pane = 1
    if "rsi" in show:
        rsi = _line(titles["rsi"], bars.line(pn["rsi"]), "#AB47BC", pane, lastValueVisible=True)
        rsi["priceLines"] = _bands(rsi_p.get("oversold", 30), rsi_p.get("overbought", 70))
        spec["series"].append(rsi)
        pane += 1
    if "macd" in show:
        spec["series"] += _macd(bars, pn["macd_hist"], pn["macd"], pn["macd_signal"], pane)
    return spec


# ------------------------------------------------------------------------------------------- news and financials page
SENTIMENT_COLORS = {"positive": UP, "negative": DOWN, "neutral": "#6B7A99"}
EVENT_MARKS = {
    "earnings": "square",
    "dividend": "circle",
    "corporate_action": "square",
    "agm": "circle",
    "board_meeting": "circle",
    "rating": "square",
    "price_sensitive": "arrowDown",
    "notice": "circle",
}
EVENT_LETTERS = {
    "earnings": "E",
    "dividend": "D",
    "corporate_action": "C",
    "agm": "A",
    "board_meeting": "B",
    "rating": "R",
    "price_sensitive": "P",
    "notice": "N",
}


def add_event_markers(spec: dict, d: dict, events: list[dict], labels: dict[str, str]) -> dict:
    """Mark each announcement above the candle of its day 0 (first session that could react), shaped and lettered
    by type and coloured by the keyword sentiment. The crosshair legend shows the titles of that day's events.
    `d` is the chart response the spec was built from."""
    bars = Bars(d["candles"])
    if not bars.times:
        return spec
    candles = next(s for s in spec["series"] if s["type"] == "candlestick")
    for e in events:
        etype = e["event_type"]
        if etype not in EVENT_MARKS:
            continue
        day = e.get("day0") or e["published_date"]
        if to_time(day, bars.intraday) < bars.times[0] or to_time(day, bars.intraday) > bars.times[-1]:
            continue
        t = bars.snap(day)
        color = SENTIMENT_COLORS.get(e.get("sentiment_label"), NEUTRAL)
        candles["markers"].append(
            {
                "time": t,
                "position": "aboveBar",
                "shape": EVENT_MARKS[etype],
                "color": color,
                "text": EVENT_LETTERS.get(etype, ""),
                "size": 1,
            }
        )
        car = e.get("car_5")
        car_text = f" · 5-day abnormal {car:+.2f}%" if isinstance(car, (int, float)) else ""
        _info(spec, t, f"{labels.get(etype, etype)}: {e['title'][:90]} ({e.get('sentiment_label') or 'neutral'}){car_text}")
    return spec
