import pandas as pd
import streamlit as st
from api import call, guard, tickers_with_banner
from auth import require_login

st.set_page_config(page_title="Price board", page_icon="📋", layout="wide")
require_login()
st.title("Price board")
st.caption(
    "The last session of every active DSE share: last traded price, change, open, high, low, volume, value and trades. "
    "Search, filter by sector, category or direction, and click a column header to sort."
)
if not tickers_with_banner():
    st.stop()

STATUS_LABELS = {"all": "All", "gainers": "Gainers", "losers": "Losers", "unchanged": "Unchanged", "not_traded": "Not traded"}
SORTS = {
    "symbol": "Code (A-Z)",
    "change_pct": "Change %",
    "value_mn": "Value",
    "volume": "Volume",
    "trades": "Trades",
    "close": "Price",
    "sector": "Sector",
}
COLUMNS = {
    "symbol": "Code",
    "name": "Company",
    "sector": "Sector",
    "category": "Cat.",
    "close": "LTP",
    "change": "Change",
    "change_pct": "Change %",
    "open": "Open",
    "high": "High",
    "low": "Low",
    "prev_close": "Prev. close",
    "volume": "Volume",
    "value_mn": "Value (mn)",
    "trades": "Trades",
    "last_date": "Last traded",
}
FORMATS = {
    "close": "{:,.2f}",
    "change": "{:+,.2f}",
    "change_pct": "{:+.2f}%",
    "open": "{:,.2f}",
    "high": "{:,.2f}",
    "low": "{:,.2f}",
    "prev_close": "{:,.2f}",
    "volume": "{:,.0f}",
    "value_mn": "{:,.2f}",
    "trades": "{:,.0f}",
}
UP, DOWN, FLAT = "color: #16a34a", "color: #dc2626", "color: #2563eb"

c1, c2, c3 = st.columns([2, 2, 1])
search = c1.text_input("Search", placeholder="Code, company or sector", max_chars=60)
picked_sectors = c2.multiselect("Sectors", st.session_state.get("pb_sector_options", []), placeholder="All sectors")
picked_cats = c3.multiselect("Category", ["A", "B", "N", "Z", "SME"], placeholder="All")
c4, c5, c6, c7 = st.columns([2, 1, 2, 2])
sort = c4.selectbox("Sort by", list(SORTS), format_func=SORTS.get)
descending = c5.toggle("Descending", value=sort not in ("symbol", "sector"))
view = c6.radio("View", ["One table", "By sector"], horizontal=True)
refresh = c7.selectbox(
    "Auto-refresh",
    [0, 30, 60, 300],
    format_func=lambda s: "Off" if not s else f"Every {s // 60} min" if s >= 60 else f"Every {s} s",
    help="Reloads the board from the database. Prices change when the DSE data is refreshed (sidebar button or the daily update).",
)


def styled(df: pd.DataFrame):
    """Colour LTP and change by direction: green up, red down, blue unchanged, grey not traded."""
    colour = df["status"].map({"gainers": UP, "losers": DOWN, "unchanged": FLAT}).fillna("color: #9ca3af")
    cols = [c for c in COLUMNS if c in df.columns and not (c == "name" and df[c].isna().all())]

    def paint(frame: pd.DataFrame) -> pd.DataFrame:
        out = pd.DataFrame("", index=frame.index, columns=frame.columns)
        for c in ("close", "change", "change_pct"):
            out[c] = colour.loc[frame.index]
        return out

    return df[cols].style.apply(paint, axis=None).format(na_rep="–").format(FORMATS, na_rep="–")


def show(df: pd.DataFrame, height: int | None = None) -> None:
    st.dataframe(
        styled(df),
        hide_index=True,
        use_container_width=True,
        height=height,
        column_config={k: st.column_config.Column(v) for k, v in COLUMNS.items()},
    )


@st.fragment(run_every=refresh or None)
def board() -> None:
    status = st.session_state.get("pb_status", "all")
    params = {"search": search or None, "sector": picked_sectors, "category": picked_cats, "status": status, "sort": sort}
    params["order"] = "desc" if descending else "asc"
    data = guard(call, "GET", "/api/v1/market/price-board", params=params, timeout=120)
    if not data:
        return
    if st.session_state.get("pb_sector_options") != data["sectors"]:
        st.session_state["pb_sector_options"] = data["sectors"]  # fill the sector filter from the stored data
        st.rerun()

    b = data["breadth"]
    st.segmented_control(
        "Show",
        list(STATUS_LABELS),
        format_func=lambda s: f"{STATUS_LABELS[s]} ({b[s]})",
        key="pb_status",
        default="all",
    )
    t = data["totals"]
    m = st.columns(4)
    m[0].metric("Session", data["as_of"])
    m[1].metric("Shares shown", f"{data['count']:,}")
    m[2].metric("Value (BDT mn)", f"{t['value_mn'] or 0:,.1f}")
    m[3].metric("Volume", f"{t['volume'] or 0:,.0f}")
    st.caption(
        f"Value is DSE's traded value where the day-end data has it, otherwise close x volume. "
        f"Not traded = no trade in the {data['as_of']} session; those rows show their last close."
        + (f" Refreshing every {refresh} s." if refresh else "")
    )

    df = pd.DataFrame(data["rows"])
    if df.empty:
        st.info("No share matches these filters.")
        return
    if view == "One table":
        show(df, height=min(38 + 35 * len(df), 800))
        return
    for sector, part in df.groupby(df["sector"].fillna("Unknown sector"), sort=True):
        up, down = int((part["status"] == "gainers").sum()), int((part["status"] == "losers").sum())
        avg = part["change_pct"].mean()
        label = f"{sector} · {len(part)} shares · ▲ {up} ▼ {down}" + (f" · avg {avg:+.2f}%" if pd.notna(avg) else "")
        with st.expander(label, expanded=len(df) <= 60):
            show(part.drop(columns=["sector"]))


board()
