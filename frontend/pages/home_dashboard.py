"""Home: the last DSE session at a glance (indices, breadth, top gainers and losers, sector heatmap, latest news)."""

import brand
import pandas as pd
import streamlit as st
from api import call, tickers_with_banner
from auth import require_login
from charts import sector_treemap
from i18n import t

require_login()
st.title(t("dash.title"))
st.caption(t("dash.caption"))

data = tickers_with_banner(include_indices=True)
if not data:
    st.stop()
if not data["tickers"]:
    st.info(t("dash.no_data"))
    st.stop()
as_of = data.get("last_date")


@st.cache_data(ttl=300, show_spinner=False)
def load(path: str, params: dict | None, last_date: str | None):  # last_date busts the cache after a data refresh
    return call("GET", path, params=params, timeout=120)


def safe(path: str, params: dict | None = None):
    try:
        return load(path, params, as_of)
    except Exception:  # one missing block must not take the whole dashboard down
        return None


# ---- indices ----
st.subheader(t("dash.indices"))
indices = brand.index_snapshot()
if indices:
    cols = st.columns(len(indices))
    for col, idx in zip(cols, indices):
        bars = (safe(f"/api/v1/ohlcv/{idx['code']}", {"limit": 60}) or {}).get("bars", [])
        col.metric(
            idx["label"],
            f"{idx['close']:,.2f}" if idx["close"] is not None else "–",
            f"{idx['change']:+,.2f} ({idx['change_pct']:+.2f}%)" if idx["change_pct"] is not None else None,
            chart_data=[b["close"] for b in bars] or None,
            chart_type="area",
            border=True,
            help=f"{t('ticker.as_of')} {idx['as_of']}",
        )
else:
    st.caption(t("ticker.unavailable"))

# ---- breadth ----
ov = safe("/api/v1/market/overview", {"top": 8})
if ov:
    st.subheader(t("dash.breadth"))
    b = ov["breadth"]
    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric(t("dash.advancers"), b["advancers"], border=True)
    m2.metric(t("dash.decliners"), b["decliners"], border=True)
    m3.metric(t("dash.unchanged"), b["unchanged"], border=True)
    m4.metric(t("dash.traded"), f"{ov['traded']:,}", help=f"{ov['traded']} / {ov['universe']}", border=True)
    m5.metric(t("dash.turnover"), f"{(ov['turnover_bdt'] or 0) / 1e6:,.1f}", border=True)
    moved = (b["advancers"] or 0) + (b["decliners"] or 0) + (b["unchanged"] or 0)
    if moved:
        up, down = b["advancers"] / moved * 100, b["decliners"] / moved * 100
        st.html(
            f'<div style="display:flex;height:10px;border-radius:6px;overflow:hidden;margin:.2rem 0 .8rem 0">'
            f'<div style="width:{up:.1f}%;background:{brand.UP}"></div>'
            f'<div style="width:{100 - up - down:.1f}%;background:{brand.FLAT}"></div>'
            f'<div style="width:{down:.1f}%;background:{brand.DOWN}"></div></div>'
        )

    cols = {
        "symbol": st.column_config.TextColumn(t("col.code")),
        "close": st.column_config.NumberColumn(t("col.close"), format="%.2f"),
        "change_pct": st.column_config.NumberColumn(t("col.change_pct"), format="%+.2f%%"),
        "turnover_mn": st.column_config.NumberColumn(t("col.turnover"), format="%,.1f"),
    }

    def movers(rows: list[dict]):
        if not rows:
            st.caption("–")
            return
        df = pd.DataFrame(rows)
        df["turnover_mn"] = df["turnover_bdt"].fillna(0) / 1e6
        df = df[list(cols)]
        styled = df.style.map(lambda v: f"color:{brand.colour(v)};font-weight:600", subset=["change_pct"])
        st.dataframe(styled, hide_index=True, use_container_width=True, column_config=cols)

    left, right = st.columns(2)
    with left:
        st.subheader(f":green[▲] {t('dash.gainers')}")
        movers(ov["gainers"])
    with right:
        st.subheader(f":red[▼] {t('dash.losers')}")
        movers(ov["losers"])
    st.page_link("pages/4_Market_Overview.py", label=t("dash.more_movers"))

# ---- sectors and news ----
left, right = st.columns([3, 2])
with left:
    st.subheader(t("dash.heatmap"))
    sec = safe("/api/v1/market/sectors")
    if sec and sec.get("sectors"):
        st.caption(t("dash.heatmap_caption"))
        fig = sector_treemap(sec["sectors"])
        fig.update_layout(height=420)
        st.plotly_chart(fig, use_container_width=True)
        st.page_link("pages/5_Sectors.py", label=t("dash.more_sectors"))
    else:
        st.caption("–")
with right:
    st.subheader(t("dash.news"))
    news = safe("/api/v1/news", {"limit": 12})
    items = (news or {}).get("items", [])
    if items:
        df = pd.DataFrame(items)[["published_date", "symbol", "title"]]
        st.dataframe(
            df,
            hide_index=True,
            use_container_width=True,
            height=420,
            column_config={
                "published_date": st.column_config.TextColumn(t("col.date"), width="small"),
                "symbol": st.column_config.TextColumn(t("col.code"), width="small"),
                "title": st.column_config.TextColumn(t("col.title"), width="large"),
            },
        )
        st.page_link("pages/10_News_and_Financials.py", label=t("dash.more_news"))
    else:
        st.caption(t("dash.no_news"))

st.caption(t("brand.disclaimer"))
