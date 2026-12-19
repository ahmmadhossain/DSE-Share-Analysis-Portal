from datetime import date

import lwchart
import streamlit as st
from api import call, market_get, tickers_with_banner
from auth import require_login
from chart_default import BOARD_PARAMS, default_symbol, pick_note
from i18n import lang
from seasonality import render as render_seasonality
from tv_charts import interactive_chart

require_login()
st.title("Chart")
st.caption(
    "Interactive candlestick chart on the stored DSE prices. Drag to pan, scroll or pinch to zoom, drag the price axis to "
    "stretch it; the legend follows the crosshair. The chart toolbar has quick ranges, a log scale, a PNG snapshot and a "
    "light/dark switch."
)

data = tickers_with_banner()
if not data:
    st.stop()
if not data["tickers"]:
    st.info("No DSE data yet. Open the **Data** page and import dse_data.csv.")
    st.stop()

TF = {"D": "Daily", "W": "Weekly", "M": "Monthly"}
HISTORY = {"6 months": 0.5, "1 year": 1, "3 years": 3, "5 years": 5, "10 years": 10, "All": None}
BARS_PER_YEAR = {"D": 245, "W": 52, "M": 12}
AVERAGES = {"sma": "SMA", "ema": "EMA", "bollinger": "Bollinger Bands"}
PANELS = {"volume": "Volume", "rsi": "RSI", "macd": "MACD"}
ENGINE = {
    "swings": "Swing points (HH/HL/LH/LL)",
    "fibonacci": "Fibonacci levels",
    "signals": "Signal history",
    "plan": "Today's signal, stop & targets",
}

labels = {t["symbol"]: f"{t['symbol']}  ·  {t.get('name') or t['sector'] or 'Unknown sector'}" for t in data["tickers"]}
symbols = list(labels)
wanted = st.query_params.get("symbol")
if wanted is None:
    # Opened from the menu: start on the day's top category A gainer, from the cached price board (one shared call per
    # data version). A ?symbol= link from another page always wins.
    board = market_get("/api/v1/market/price-board", BOARD_PARAMS, quiet=True)
    wanted, pick = default_symbol(board, symbols)
    st.session_state["chart_auto"] = {"symbol": wanted, "pick": pick, "as_of": (board or {}).get("as_of")}
elif (st.session_state.get("chart_auto") or {}).get("symbol") != wanted:
    st.session_state.pop("chart_auto", None)  # the share came from a link or was picked by hand
c1, c2, c3, c4 = st.columns([3, 2, 2, 2])
symbol = c1.selectbox("Share (type to search)", symbols, index=symbols.index(wanted) if wanted in symbols else 0, format_func=labels.get)
st.query_params["symbol"] = symbol  # the address bar now links straight to this share
auto = st.session_state.get("chart_auto") or {}
if auto.get("pick") and auto.get("symbol") == symbol:
    st.caption(pick_note(auto["pick"], auto.get("as_of"), lang()))
tf = c2.segmented_control("Timeframe", list(TF), format_func=TF.get, default="D") or "D"
history = c3.selectbox("History", list(HISTORY), index=1, help="Bars loaded; zoom and pan inside them")
adjusted = (
    c4.radio(
        "Prices",
        ["Adjusted", "Unadjusted"],
        horizontal=True,
        help="Adjusted: history scaled for bonus/rights issues, so there are no artificial gaps (indicators always use this). "
        "Unadjusted: the prices actually traded, undoing the corporate actions recorded by the DSE updater.",
    )
    == "Adjusted"
)
st.caption("Hourly is not offered: the DSE data stored here is end-of-day only.")

o1, o2, o3 = st.columns([2, 2, 3])
avg_pick = o1.multiselect("Overlays", list(AVERAGES), default=["ema", "bollinger"], format_func=AVERAGES.get)
panel_pick = o2.multiselect("Panels", list(PANELS), default=list(PANELS), format_func=PANELS.get)
engine_pick = o3.multiselect("From our engines", list(ENGINE), default=list(ENGINE), format_func=ENGINE.get)


def periods(text: str) -> list[int]:
    out = []
    for part in text.replace(";", ",").split(","):
        if part.strip().isdigit() and 2 <= int(part) <= 400:
            out.append(int(part))
    return out


with st.expander("Indicator settings and drawing aids"):
    s1, s2, s3, s4 = st.columns(4)
    sma_text = s1.text_input("SMA periods", "50, 200", help="Comma-separated, 2 to 400")
    ema_text = s2.text_input("EMA periods", "20, 50", help="Comma-separated, 2 to 400")
    bb_period = s3.number_input("Bollinger period", 2, 400, 20)
    bb_std = s4.number_input("Bollinger width (std. dev.)", 0.5, 4.0, 2.0, step=0.5)
    st.markdown("**Horizontal lines** (kept while you switch layers)")
    hline_text = st.text_input("Prices", "", placeholder="e.g. 250, 262.5", label_visibility="collapsed")
    st.markdown("**Trendline** between two points")
    t1, t2, t3, t4, t5 = st.columns([1, 2, 1, 2, 1])
    use_trend = t1.toggle("Draw", key="trend_on")
    tr_d0 = t2.date_input("From date", value=None, key="trend_d0")
    tr_p0 = t3.number_input("Price", min_value=0.0, value=0.0, key="trend_p0")
    tr_d1 = t4.date_input("To date", value=None, key="trend_d1")
    tr_p1 = t5.number_input("Price ", min_value=0.0, value=0.0, key="trend_p1")
    st.caption("Lines set here are drawn on the chart and stay until you change them.")

years = HISTORY[history]
limit = 10000 if years is None else max(20, int(years * BARS_PER_YEAR[tf]))
params = {
    "timeframe": tf,
    "limit": limit,
    "adjusted": adjusted,
    "sma": periods(sma_text) or [50],
    "ema": periods(ema_text) or [20],
    "bb_period": int(bb_period),
    "bb_std": float(bb_std),
    "engine": bool({"fibonacci", "plan"} & set(engine_pick)),
}


@st.cache_data(ttl=300, show_spinner=False)
def fetch(sym: str, p: tuple, as_of):  # as_of (last stored date) busts the cache after a data refresh
    return call("GET", f"/api/v1/chart/{sym}", params=dict(p), timeout=180)


try:
    with st.spinner("Loading chart…"):
        d = fetch(symbol, tuple((k, tuple(v) if isinstance(v, list) else v) for k, v in params.items()), data.get("last_date"))
except Exception as exc:  # ApiError or transport failure
    st.error(str(exc))
    st.stop()

c = d["candles"]
last, prev = c["close"][-1], c["close"][-2] if len(c["close"]) > 1 else None
eng = d.get("engine") or {}
m = st.columns(5)
m[0].metric(
    f"Close ({ {'W': 'week of ', 'M': 'month of '}.get(tf, '') }{d['last_date']})",
    f"{last:,.2f}",
    f"{(last / prev - 1) * 100:+.2f}%" if prev else None,
)
m[1].metric(f"Low – high ({history.lower()})", f"{min(c['low']):.3g}–{max(c['high']):.3g}")
m[2].metric("Bars", f"{d['bars']:,} of {d['bars_available']:,}", help=f"{TF[tf]} bars from {d['first_date']}")
if eng.get("signal"):
    m[3].metric("Signal (Daily)", eng["signal"]["action"], f"score {eng['signal']['score']:.0f}", delta_color="off")
    struct = eng.get("structure") or {}
    m[4].metric(f"Structure ({TF[tf]})", (struct.get("trend") or "–").capitalize(), struct.get("bos") and f"{struct['bos']} BOS")

hlines = [float(v) for v in hline_text.replace(";", ",").split(",") if v.strip().replace(".", "", 1).isdigit()]
trend = None
if use_trend and tr_d0 and tr_d1 and tr_p0 > 0 and tr_p1 > 0:
    trend = {"x0": tr_d0.isoformat(), "y0": tr_p0, "x1": tr_d1.isoformat(), "y1": tr_p1}
elif use_trend:
    st.info(f"Pick two dates between {d['first_date']} and {date.today()} and a price for each to draw the trendline.")

show = set(avg_pick) | set(panel_pick) | set(engine_pick)
lwchart.render(interactive_chart(d, show, hlines, trend), key="chart_page", filename=f"{symbol}_{tf}")

notes = []
if d["engine_note"]:
    notes.append(d["engine_note"].capitalize() + ".")
if not adjusted:
    notes.append(
        "Unadjusted: undoing " + ", ".join(f"{a['ex_date']} (x{a['ratio']:.3f})" for a in d["adjustments"]) + "."
        if d["adjustments"]
        else "No corporate actions recorded for this share since the historical file, so both views are the same."
    )
    notes.append("RSI, MACD, Fibonacci levels, stop and targets stay on the adjusted scale.")
if "signals" in show and not d["signals"]:
    notes.append("No stored signals in this window yet: they are saved each time the share is analysed or scanned.")
if notes:
    st.caption(" ".join(notes))

left, right = st.columns(2)
fib = eng.get("fibonacci")
with left:
    if fib:
        a = fib["anchor"]
        st.subheader(f"Fibonacci ({TF[tf]})")
        st.caption(f"Leg {a['direction']}: low {a['low']:,.2f} on {a['low_date']}, high {a['high']:,.2f} on {a['high_date']}")
        st.dataframe(
            [{"Level": f"{lv['kind']} {lv['ratio']}", "Price": round(lv["price"], 2)} for lv in fib["levels"]],
            hide_index=True,
            use_container_width=True,
        )
with right:
    plan = eng.get("plan")
    if plan:
        st.subheader("Risk plan (Daily)")
        st.dataframe(
            [
                {"Item": "Entry", "Value": plan["entry"]},
                {"Item": "Stop-loss", "Value": plan["stop_loss"]},
                *({"Item": f"Target {i}", "Value": t} for i, t in enumerate(plan["targets"], 1)),
                {"Item": "Reward : risk", "Value": plan["risk_reward"]},
            ],
            hide_index=True,
            use_container_width=True,
        )
        if eng["signal"]["why"]:
            st.caption("Why: " + " · ".join(eng["signal"]["why"]))

render_seasonality(symbol, data.get("last_date"))
