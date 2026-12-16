import pandas as pd
import streamlit as st
from api import call, guard, tickers_with_banner
from auth import require_login

st.set_page_config(page_title="Signals & Portfolio", page_icon="📋", layout="wide")
require_login()
st.title("Signals and portfolio")
tickers_with_banner()

tab_sig, tab_plan = st.tabs(["Signal scanner", "Portfolio plan"])
with tab_sig:
    action = st.selectbox("Filter", ["All", "Buy", "Watchlist", "Hold", "Sell"])
    st.caption("Scans every active DSE share (≈400). The first scan after a data update takes 1-2 minutes; later scans are instant.")
    if st.button("Scan all shares", type="primary"):
        with st.spinner("Scanning all active DSE shares…"):
            out = guard(call, "GET", "/api/v1/signals", params={} if action == "All" else {"action": action}, timeout=900)
        if out:
            if out["signals"]:
                df = pd.DataFrame(out["signals"]).drop(columns=["ai_trusted"])
                df["alignment"] = df["alignment"].apply(lambda a: " ".join(f"{k}:{v[:4]}" for k, v in a.items()))
                st.dataframe(df, hide_index=True, use_container_width=True)
            else:
                st.info("No shares match this filter.")
            for s in out["skipped"]:
                st.caption(f"Skipped {s['symbol']}: {s['reason']}")

with tab_plan:
    c1, c2, c3 = st.columns(3)
    capital = c1.number_input("Capital (BDT)", min_value=10_000, value=1_000_000, step=50_000)
    holdings = c2.slider("Max holdings", 1, 20, 10)
    cap = c3.slider("Max per position (%)", 5, 50, 15)
    mode = st.radio("Allocation", ["confidence_weighted", "equal"], horizontal=True)
    save = st.checkbox("Save this plan as portfolio 'default'")
    if st.button("Build plan", type="primary"):
        with st.spinner("Ranking and allocating…"):
            out = guard(
                call,
                "POST",
                "/api/v1/portfolio/plan",
                timeout=900,
                json={"capital": capital, "max_holdings": holdings, "max_position_pct": cap, "allocation_mode": mode, "save": save},
            )
        if out:
            for a in out["alerts"]:
                st.warning(a["message"])
            if out["allocations"]:
                st.dataframe(pd.DataFrame(out["allocations"]).drop(columns=["targets"]), hide_index=True, use_container_width=True)
            rs = out["risk_summary"]
            m1, m2, m3 = st.columns(3)
            m1.metric("Invested", f"{rs['invested_pct']:.1f}%")
            m2.metric("Cash left (BDT)", f"{out['cash']:,.0f}")
            m3.metric("Loss if every stop hits", f"{rs['total_risk_pct']:.2f}% of capital")
