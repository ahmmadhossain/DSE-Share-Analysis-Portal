import pandas as pd
import streamlit as st
from api import call, guard, tickers_with_banner
from auth import require_login

st.set_page_config(page_title="Market Overview", page_icon="🏁", layout="wide")
require_login()
st.title("Market overview")
st.caption("Top movers, breadth, 52-week extremes and period returns for active DSE shares, from the stored daily prices.")
tickers_with_banner()

top = st.sidebar.slider("Rows per table", 5, 30, 10)
data = guard(call, "GET", "/api/v1/market/overview", params={"top": top}, timeout=120)
if not data:
    st.stop()

b = data["breadth"]
m1, m2, m3, m4, m5 = st.columns(5)
m1.metric("Session", data["as_of"], help=f"Compared with the previous session, {data['previous_date']}")
m2.metric("Shares traded", f"{data['traded']} / {data['universe']}")
m3.metric("Advancers / decliners", f"{b['advancers']} / {b['decliners']}", help=f"{b['unchanged']} unchanged")
m4.metric("Turnover (BDT mn)", f"{(data['turnover_bdt'] or 0) / 1e6:,.1f}", help="Sum of close x volume over traded shares")
m5.metric("New 52-week highs / lows", f"{data['at_52w_high_count']} / {data['at_52w_low_count']}")

MOVER_COLS = {
    "symbol": st.column_config.TextColumn("Code"),
    "sector": "Sector",
    "close": st.column_config.NumberColumn("Close", format="%.2f"),
    "change": st.column_config.NumberColumn("Change", format="%+.2f"),
    "change_pct": st.column_config.NumberColumn("Change %", format="%+.2f%%"),
    "volume": st.column_config.NumberColumn("Volume", format="%d"),
    "turnover_bdt": st.column_config.NumberColumn("Turnover (BDT)", format="%,.0f"),
    "rel_volume": st.column_config.NumberColumn("Volume vs 20-day avg", format="%.1fx"),
    "high_52w": st.column_config.NumberColumn("52w high", format="%.2f"),
    "low_52w": st.column_config.NumberColumn("52w low", format="%.2f"),
    "pct_from_52w_high": st.column_config.NumberColumn("From 52w high", format="%+.1f%%"),
    "pct_from_52w_low": st.column_config.NumberColumn("From 52w low", format="%+.1f%%"),
}


def table(rows: list[dict], cols: list[str], empty: str = "Nothing to show."):
    if not rows:
        st.caption(empty)
        return
    df = pd.DataFrame(rows)[cols]
    st.dataframe(df, hide_index=True, use_container_width=True, column_config={c: MOVER_COLS.get(c, c) for c in cols})


movers = ["symbol", "sector", "close", "change", "change_pct", "volume", "turnover_bdt"]
tab_move, tab_trade, tab_52, tab_ret = st.tabs(["Gainers and losers", "Most traded", "52-week highs and lows", "Returns"])
with tab_move:
    left, right = st.columns(2)
    with left:
        st.subheader("Top gainers")
        table(data["gainers"], movers)
    with right:
        st.subheader("Top losers")
        table(data["losers"], movers)
with tab_trade:
    left, right = st.columns(2)
    with left:
        st.subheader("By turnover")
        table(data["most_traded"], movers)
    with right:
        st.subheader("By volume")
        table(data["most_volume"], movers)
    st.subheader("Volume spikes")
    st.caption("Traded at least twice their average volume of the previous 20 sessions.")
    table(data["volume_spikes"], movers + ["rel_volume"], "No share traded twice its usual volume this session.")
with tab_52:
    rng = ["symbol", "sector", "close", "change_pct", "high_52w", "low_52w", "pct_from_52w_low", "pct_from_52w_high"]
    left, right = st.columns(2)
    with left:
        st.subheader("New 52-week highs")
        table(data["at_52w_high"], rng, "No share set a new 52-week high this session.")
    with right:
        st.subheader("New 52-week lows")
        table(data["at_52w_low"], rng, "No share set a new 52-week low this session.")
with tab_ret:
    labels = {"7d": "7 days", "30d": "30 days", "90d": "90 days", "365d": "1 year"}
    period = st.radio("Period", list(labels), format_func=labels.get, horizontal=True, index=1)
    r = data["returns"][period]
    if r["median_pct"] is not None:
        st.caption(f"Median return across active shares over {labels[period]}: **{r['median_pct']:+.2f}%**")
    col = f"ret_{period}"
    cfg = {col: st.column_config.NumberColumn(f"Return ({labels[period]})", format="%+.2f%%")}
    left, right = st.columns(2)
    for frame, title, rows in ((left, "Best", r["best"]), (right, "Worst", r["worst"])):
        with frame:
            st.subheader(title)
            if rows:
                st.dataframe(
                    pd.DataFrame(rows),
                    hide_index=True,
                    use_container_width=True,
                    column_config={**{k: MOVER_COLS.get(k, k) for k in rows[0]}, **cfg},
                )

st.caption(
    "Returns compare the latest close with the last close on or before the start of the period. Prices are adjusted for recorded corporate actions."
)
