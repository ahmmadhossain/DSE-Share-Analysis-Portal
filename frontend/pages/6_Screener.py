import pandas as pd
import streamlit as st
from api import call, guard, tickers_with_banner
from auth import require_login

st.set_page_config(page_title="Screener", page_icon="🔎", layout="wide")
require_login()
st.title("Screener")
st.caption(
    "Filter every active DSE share by price, change, RSI, volume spike, 52-week position, sector, category and signal. Save filters to reuse them."
)
data = tickers_with_banner()
if not data:
    st.stop()

sectors = sorted({t["sector"] for t in data["tickers"] if t["sector"]})
screens = guard(call, "GET", "/api/v1/screens") or {"saved": [], "presets": []}
choices = (
    {"(new screen)": {}}
    | {f"⭐ {s['name']}": s["filters"] for s in screens["saved"]}
    | {f"Preset: {p['name']}": p["filters"] for p in screens["presets"]}
)
picked = st.selectbox("Start from", list(choices))
f0 = choices[picked]


def rng(label: str, lo_key: str, hi_key: str, lo: float, hi: float, step: float):
    """Slider for a min/max pair; a bound left at the end of the scale means 'no limit'."""
    vals = st.slider(label, lo, hi, (float(f0.get(lo_key, lo)), float(f0.get(hi_key, hi))), step=step, key=f"{picked}-{label}")
    return {lo_key: vals[0] if vals[0] > lo else None, hi_key: vals[1] if vals[1] < hi else None}


with st.form("screen"):
    c1, c2, c3 = st.columns(3)
    with c1:
        f_sectors = st.multiselect("Sectors", sectors, default=[s for s in f0.get("sectors", []) if s in sectors])
        f_cats = st.multiselect("Category", ["A", "B", "N", "Z", "SME"], default=f0.get("categories", []))
        f_signals = st.multiselect(
            "Signal", ["Buy", "Watchlist", "Hold", "Sell"], default=f0.get("signals", []), help="Uses the signals stored by the last scan."
        )
        traded = st.checkbox("Traded in the last session only", value=f0.get("traded_today", False))
    with c2:
        r_rsi = rng("RSI (14)", "rsi_min", "rsi_max", 0.0, 100.0, 1.0)
        r_chg = rng("Change in last session (%)", "change_pct_min", "change_pct_max", -10.0, 10.0, 0.5)
        r_30 = rng("Return over 30 days (%)", "ret_30d_min", "ret_30d_max", -50.0, 50.0, 1.0)
    with c3:
        p_lo = st.number_input("Price from (BDT)", 0.0, value=float(f0.get("price_min", 0.0)), step=5.0)
        p_hi = st.number_input("Price to (BDT, 0 = no limit)", 0.0, value=float(f0.get("price_max", 0.0)), step=5.0)
        rel = st.number_input("Volume at least x its 20-day average (0 = any)", 0.0, value=float(f0.get("min_rel_volume", 0.0)), step=0.5)
        near_hi = st.number_input(
            "Within % of 52-week high (0 = any)", 0.0, 100.0, value=float(f0.get("within_pct_of_52w_high", 0.0)), step=1.0
        )
        turnover = st.number_input("Min. turnover (BDT mn)", 0.0, value=float(f0.get("min_turnover_bdt", 0.0)) / 1e6, step=1.0)
    s1, s2 = st.columns([3, 1])
    sort_by = s1.selectbox(
        "Sort by",
        [
            "turnover_bdt",
            "change_pct",
            "rsi14",
            "rel_volume",
            "ret_7d",
            "ret_30d",
            "ret_365d",
            "pct_from_52w_high",
            "signal_score",
            "close",
        ],
    )
    desc = s2.radio("Order", ["High to low", "Low to high"]) == "High to low"
    submitted = st.form_submit_button("Run screen", type="primary")

filters = {
    "sectors": f_sectors or None,
    "categories": f_cats or None,
    "signals": f_signals or None,
    "traded_today": traded or None,
    **r_rsi,
    **r_chg,
    **r_30,
    "price_min": p_lo or None,
    "price_max": p_hi or None,
    "min_rel_volume": rel or None,
    "within_pct_of_52w_high": near_hi or None,
    "min_turnover_bdt": turnover * 1e6 or None,
}
filters = {k: v for k, v in filters.items() if v is not None}

if submitted or picked != "(new screen)":
    out = guard(call, "POST", "/api/v1/screener", json={"filters": filters, "sort_by": sort_by, "descending": desc, "limit": 500})
    if out:
        st.subheader(f"{out['matches']} of {out['universe']} shares match · {out['as_of']}")
        for n in out["notes"]:
            st.info(n)
        if out["rows"]:
            df = pd.DataFrame(out["rows"]).drop(columns=["name", "high", "low", "prev_close", "last_date"], errors="ignore")
            st.dataframe(
                df,
                hide_index=True,
                use_container_width=True,
                column_config={
                    "symbol": "Code",
                    "close": st.column_config.NumberColumn("Close", format="%.2f"),
                    "change": st.column_config.NumberColumn("Change", format="%+.2f"),
                    "change_pct": st.column_config.NumberColumn("Change %", format="%+.2f%%"),
                    "turnover_bdt": st.column_config.NumberColumn("Turnover (BDT)", format="%,.0f"),
                    "rel_volume": st.column_config.NumberColumn("Vol / 20d avg", format="%.1fx"),
                    "rsi14": st.column_config.NumberColumn("RSI 14", format="%.0f"),
                    **{
                        c: st.column_config.NumberColumn(c.replace("_", " "), format="%+.1f%%")
                        for c in df.columns
                        if c.startswith(("ret_", "pct_from"))
                    },
                },
            )
            st.download_button("Download CSV", df.to_csv(index=False), "screen.csv", "text/csv")

with st.expander("Save these filters"):
    name = st.text_input("Screen name", value=picked.removeprefix("⭐ ") if picked.startswith("⭐") else "")
    c1, c2 = st.columns(2)
    if c1.button("Save screen", disabled=not name.strip()):
        if guard(call, "PUT", f"/api/v1/screens/{name.strip()}", json=filters):
            st.success(f"Saved '{name.strip()}'.")
            st.rerun()
    if picked.startswith("⭐") and c2.button("Delete this saved screen"):
        guard(call, "DELETE", f"/api/v1/screens/{picked.removeprefix('⭐ ')}")
        st.rerun()
