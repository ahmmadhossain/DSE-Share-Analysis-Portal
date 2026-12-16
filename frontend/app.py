import pandas as pd
import streamlit as st
from api import call, tickers_with_banner
from charts import price_chart

st.set_page_config(page_title="DSE Signal Portal", page_icon="📈", layout="wide")
st.title("DSE Signal Portal")
st.caption(
    "Multi-timeframe analysis, signals and risk plans for Dhaka Stock Exchange shares, on real DSE daily prices "
    "(2000 onward, kept current from www.dse.com.bd). Decision support, not investment advice."
)

data = tickers_with_banner()
if not data:
    st.stop()
if not data["tickers"]:
    st.info("No DSE data yet. Open the **Data** page and import dse_data.csv (the backend also does this on first start).")
    st.stop()

labels = {t["symbol"]: f"{t['symbol']}  ·  {t['sector'] or 'Unknown sector'}" for t in data["tickers"]}
symbols = list(labels)
c1, c2, c3 = st.columns([2, 2, 1])
symbol = c1.selectbox("Share", symbols, index=symbols.index("GP") if "GP" in symbols else 0, format_func=labels.get)
tf = c2.radio(
    "Chart timeframe",
    ["M", "W", "D", "H"],
    index=2,
    horizontal=True,
    format_func=lambda k: {"M": "Monthly", "W": "Weekly", "D": "Daily", "H": "Hourly"}[k],
)
capital = c3.number_input("Capital (BDT)", min_value=10_000, value=1_000_000, step=50_000)


@st.cache_data(ttl=300, show_spinner=False)
def fetch(sym, timeframe, cap, as_of):  # as_of (last stored date) busts the cache after a data refresh
    return call("GET", f"/api/v1/analysis/{sym}", params={"timeframe": timeframe, "capital": cap, "limit": 250})


try:
    with st.spinner("Analysing all timeframes…"):
        res = fetch(symbol, tf, capital, data.get("last_date"))
except Exception as exc:  # ApiError or transport failure
    st.error(str(exc))
    st.stop()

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
