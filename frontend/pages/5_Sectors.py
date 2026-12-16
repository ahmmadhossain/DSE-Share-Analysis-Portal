import pandas as pd
import streamlit as st
from api import call, guard, tickers_with_banner
from auth import require_login
from charts import returns_heatmap, sector_treemap

st.set_page_config(page_title="Sectors", page_icon="🧭", layout="wide")
require_login()
st.title("Sector performance")
st.caption("How each DSE sector moved in the last session and over longer periods, from the stored daily prices.")
tickers_with_banner()

data = guard(call, "GET", "/api/v1/market/sectors", timeout=120)
if not data:
    st.stop()
sectors = data["sectors"]
if not sectors:
    st.info("No sector data yet.")
    st.stop()

st.subheader(f"Session heatmap · {data['as_of']}")
measure = st.radio(
    "Tile colour",
    ["avg_change_pct", "turnover_weighted_change_pct", "median_change_pct"],
    format_func={
        "avg_change_pct": "Average change %",
        "turnover_weighted_change_pct": "Turnover-weighted change %",
        "median_change_pct": "Median change %",
    }.get,
    horizontal=True,
)
st.caption("Tile size is the sector's turnover. Hover a tile for breadth and its top mover.")
st.plotly_chart(sector_treemap(sectors, measure), use_container_width=True)

st.subheader("Returns by sector")
periods = {"median_ret_7d": "7 days", "median_ret_30d": "30 days", "median_ret_90d": "90 days", "median_ret_365d": "1 year"}
st.caption("Median return of the sector's active shares over each period.")
st.plotly_chart(returns_heatmap(sectors, periods), use_container_width=True)

st.subheader("Sector table")
df = pd.DataFrame(sectors)
st.dataframe(
    df[
        [
            "sector",
            "symbols",
            "traded",
            "advancers",
            "decliners",
            "avg_change_pct",
            "turnover_bdt",
            "turnover_share_pct",
            *periods,
            "top_gainer",
            "top_loser",
        ]
    ],
    hide_index=True,
    use_container_width=True,
    column_config={
        "sector": "Sector",
        "symbols": "Shares",
        "traded": "Traded",
        "advancers": "Up",
        "decliners": "Down",
        "avg_change_pct": st.column_config.NumberColumn("Avg change %", format="%+.2f%%"),
        "turnover_bdt": st.column_config.NumberColumn("Turnover (BDT)", format="%,.0f"),
        "turnover_share_pct": st.column_config.NumberColumn("Share of turnover", format="%.1f%%"),
        **{k: st.column_config.NumberColumn(v, format="%+.1f%%") for k, v in periods.items()},
        "top_gainer": "Top gainer",
        "top_loser": "Top loser",
    },
)
