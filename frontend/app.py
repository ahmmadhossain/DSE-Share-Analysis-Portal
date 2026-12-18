import pandas as pd
import streamlit as st
from api import call, guard, tickers_with_banner
from auth import require_login
from charts import price_chart

st.set_page_config(page_title="DSE Signal Portal", page_icon="📈", layout="wide")
require_login()
st.title("DSE Signal Portal")
st.caption(
    "Multi-timeframe analysis, signals and risk plans for Dhaka Stock Exchange shares, on real DSE daily prices "
    "(2000 onward, kept current from www.dse.com.bd). Decision support, not investment advice."
)

data = tickers_with_banner(include_indices=True)  # the market indices are listed first; DSEX is the default
if not data:
    st.stop()
if not data["tickers"]:
    st.info("No DSE data yet. Open the **Data** page and import dse_data.csv (the backend also does this on first start).")
    st.stop()

DEFAULT_SYMBOLS = ("00DSEX", "GP")  # first one that is stored is selected when the page opens
info = {t["symbol"]: t for t in data["tickers"]}
labels = {
    s: f"{s}  ·  {t['name']}" if t.get("asset_type") == "INDEX" and t.get("name") else f"{s}  ·  {t['sector'] or 'Unknown sector'}"
    for s, t in info.items()
}
symbols = list(labels)
default = next((symbols.index(s) for s in DEFAULT_SYMBOLS if s in info), 0)
c1, c2, c3, c4 = st.columns([2, 2, 1, 1])
symbol = c1.selectbox("Share or index", symbols, index=default, format_func=labels.get)
is_index = info[symbol].get("asset_type") == "INDEX"
tf = c2.radio(
    "Chart timeframe",
    ["M", "W", "D", "H"],
    index=2,
    horizontal=True,
    format_func=lambda k: {"M": "Monthly", "W": "Weekly", "D": "Daily", "H": "Hourly"}[k],
)
capital = c3.number_input("Capital (BDT)", min_value=10_000, value=1_000_000, step=50_000)
adjusted = (
    c4.radio(
        "Prices",
        ["Adjusted", "Unadjusted"],
        horizontal=True,
        help="Adjusted: history scaled for bonus/rights issues so the chart has no artificial gaps (indicators always use this). "
        "Unadjusted: the prices actually traded on each day, undoing the corporate actions recorded by the DSE updater.",
    )
    == "Adjusted"
)


@st.cache_data(ttl=300, show_spinner=False)
def fetch(sym, timeframe, cap, adj, as_of):  # as_of (last stored date) busts the cache after a data refresh
    return call("GET", f"/api/v1/analysis/{sym}", params={"timeframe": timeframe, "capital": cap, "limit": 250, "adjusted": adj})


@st.cache_data(ttl=300, show_spinner=False)
def fetch_stats(sym, adj, as_of):
    return call("GET", f"/api/v1/stats/{sym}", params={"adjusted": adj})


try:
    with st.spinner("Analysing all timeframes…"):
        res = fetch(symbol, tf, capital, adjusted, data.get("last_date"))
        stats = fetch_stats(symbol, adjusted, data.get("last_date"))
except Exception as exc:  # ApiError or transport failure
    st.error(str(exc))
    st.stop()

if is_index:
    last, market_last = info[symbol].get("last_date"), data.get("last_date")
    if last and market_last and last[:10] < market_last[:10]:
        st.warning(
            f"{labels[symbol]}: stored values end on {last[:10]}, while shares are stored up to {market_last[:10]}. "(
                "The daily DSE update fetches DSEX and DS30; press Refresh DSE data in the sidebar to fill the gap."
                if symbol in ("00DSEX", "00DS30")
                else "DSE's archive publishes only DSEX and DS30, so this index is not updated after the historical file."
            ),
            icon="⚠️",
        )
    st.caption("An index cannot be bought: read its signal as the direction of the market. The risk plan's share count does not apply.")

s1, s2, s3, s4, s5, s6 = st.columns(6)
s1.metric("Last close", f"{stats['close']:,.2f}", f"{stats['change_pct']:+.2f}%" if stats["change_pct"] is not None else None)
s2.metric(
    "52-week high",
    f"{stats['high_52w']:,.2f}",
    f"{stats['pct_from_52w_high']:+.1f}% from it",
    delta_color="off",
    help=f"On {stats['high_52w_date']}",
)
s3.metric(
    "52-week low",
    f"{stats['low_52w']:,.2f}",
    f"{stats['pct_from_52w_low']:+.1f}% above it",
    delta_color="off",
    help=f"On {stats['low_52w_date']}",
)
r = stats["returns_pct"]
s4.metric("7 / 30 days", " / ".join(f"{r[k]:+.1f}%" if r[k] is not None else "–" for k in ("7d", "30d")))
s5.metric("1 year / YTD", " / ".join(f"{r[k]:+.1f}%" if r[k] is not None else "–" for k in ("365d", "ytd")))
s6.metric("Avg turnover, 30 days (BDT mn)", f"{(stats['avg_turnover_30d_bdt'] or 0) / 1e6:,.1f}")
if not is_index and st.button(f"☆ Add {symbol} to my watchlist", help="See it on the Watchlist & Portfolio page"):
    if guard(call, "POST", "/api/v1/watchlist", json={"symbol": symbol}):
        st.toast(f"{symbol} added to your watchlist.")
if stats["position_in_52w_range_pct"] is not None:
    st.progress(int(stats["position_in_52w_range_pct"]), text=f"Position in the 52-week range: {stats['position_in_52w_range_pct']:.0f}%")
if not adjusted:
    if stats["adjustments"]:
        st.caption(
            "Unadjusted prices: undoing "
            + ", ".join(f"{a['ex_date']} (x{a['ratio']:.3f})" for a in stats["adjustments"])
            + ". Fibonacci levels, stop and targets stay on today's price scale."
        )
    else:
        st.caption("No corporate actions recorded for this share since the historical file, so both views are the same.")

sig, plan = res["signal"], res["plan"]
m1, m2, m3, m4 = st.columns(4)
m1.metric("Signal", sig["action"])
m2.metric("Score", f"{sig['score']:.1f} / 100")
m3.metric(
    "Confidence",
    f"{sig['confidence']:.0f}%",
    help="Rule-based confidence; adjusted by the AI model only if it passed its out-of-sample checks.",
)
m4.metric(
    "Risk score", f"{plan['risk_score']:.0f} / 100", help="Higher = riskier (volatility, liquidity, timeframe conflict, reward:risk)."
)
st.caption(f"As of {res['as_of']} · scoring weights {res['weights_version']}")

if res["chart"] is None:
    st.warning(f"The {tf} timeframe has too little data for this share (Hourly needs a source that provides intraday bars).")
else:
    d = res["per_timeframe"].get(tf)
    st.plotly_chart(price_chart(res["chart"], d["fibonacci"] if d else None, plan, tf == "D"), use_container_width=True)

left, right = st.columns(2)
with left:
    st.subheader("Why this signal")
    st.write(" · ".join(sig["why"]) or "No strong component either way.")
    st.subheader("Timeframe alignment")
    st.dataframe(
        pd.DataFrame(
            [{"Timeframe": k, "Bias": v["alignment"], "Action": v["action"], "Score": v["score"]} for k, v in res["per_timeframe"].items()]
        ),
        hide_index=True,
        use_container_width=True,
    )
    st.subheader("Score components (Daily)")
    st.bar_chart(pd.Series(res["per_timeframe"]["D"]["components"]), horizontal=True)
with right:
    st.subheader("Risk plan (Daily)")
    st.dataframe(
        pd.DataFrame(
            [
                {"Item": "Entry", "Value": plan["entry"]},
                {"Item": "Stop-loss", "Value": plan["stop_loss"]},
                {"Item": "Target 1", "Value": plan["targets"][0]},
                {"Item": "Target 2", "Value": plan["targets"][1]},
                {"Item": "Reward : risk", "Value": plan["risk_reward"]},
                {"Item": f"Shares (risking {plan['risk_amount_bdt']:,.0f} BDT)", "Value": plan["position_size"]},
            ]
        ),
        hide_index=True,
        use_container_width=True,
    )
    if plan["risk_flags"]:
        st.warning("Flags: " + ", ".join(plan["risk_flags"]))
    st.subheader("AI calibration")
    ai = res["ai"]
    if not ai:
        st.info("Model service unavailable or untrained. Showing rule-based confidence only.")
    else:
        st.write(
            f"P(+2 ATR before −1 ATR in 10 days) = **{ai['p_success']:.0%}** (base rate {ai['base_rate']:.0%}) · "
            f"P(stop hit) = **{ai['p_stop']:.0%}**"
        )
        if ai["trusted_success"]:
            st.success("This model beat its baselines out-of-sample, so it adjusts the confidence.")
        else:
            st.info("Shown for information only: the model did not beat its baselines out-of-sample, so it does not change the signal.")
    st.subheader("Trading models (Daily)")
    st.dataframe(
        pd.DataFrame(
            [
                {
                    "Model": m["model_name"],
                    "Setup": m["detected_setup"],
                    "Bias": m["bias"],
                    "Confidence": m["confidence"],
                    "Tags": ", ".join(m["rationale_tags"]),
                }
                for m in res["per_timeframe"]["D"]["models"]
            ]
        ),
        hide_index=True,
        use_container_width=True,
    )
