"""The portal's own identity: name, logo, favicon, colours, the DSEX/DS30 ticker strip and the CSS shared by every page.

The brand is our own (not the exchange's logo or design): the portal analyses data published by Dhaka Stock Exchange
but is not affiliated with it. PORTAL_NAME overrides the name shown in the header and the browser tab.
"""

import html
import os
from pathlib import Path

import streamlit as st
from api import call
from i18n import t

NAME = os.getenv("PORTAL_NAME", "DSE Insight Pro")
STATIC = Path(__file__).parent / "static"
LOGO, LOGO_DARK, ICON, FAVICON = (STATIC / f for f in ("logo.svg", "logo-dark.svg", "icon.svg", "favicon.png"))

# Market colours: green up, red down (same hues as the theme's greenColor / redColor in .streamlit/config.toml)
UP, DOWN, FLAT = "#16A06A", "#D64545", "#8A9A93"
INDICES = (("00DSEX", "DSEX"), ("00DS30", "DS30"), ("00DSES", "DSES"))


def is_dark() -> bool:
    theme = getattr(st.context, "theme", None)
    return bool(theme) and getattr(theme, "type", None) == "dark"


def colour(change: float | None) -> str:
    if change is None or abs(change) < 1e-9:
        return FLAT
    return UP if change > 0 else DOWN


def arrow(change: float | None) -> str:
    if change is None or abs(change) < 1e-9:
        return "■"
    return "▲" if change > 0 else "▼"


@st.cache_data(ttl=300, show_spinner=False)
def index_snapshot() -> list[dict]:
    """Last close and change of the stored market indices (those not stored are left out)."""
    out = []
    for code, label in INDICES:
        try:
            s = call("GET", f"/api/v1/stats/{code}", timeout=15)
        except Exception:  # not stored, or the backend is down: the strip just shows less
            continue
        out.append({"code": code, "label": label, **{k: s.get(k) for k in ("close", "change", "change_pct", "as_of")}})
    return out


def ticker_strip() -> None:
    """A slim bar with DSEX / DS30 / DSES: value, change and change %, in market green or red."""
    items = index_snapshot()
    if not items:
        st.html(f'<div class="dip-strip"><span class="dip-muted">{html.escape(t("ticker.unavailable"))}</span></div>')
        return
    cells = []
    for i in items:
        c = colour(i["change"])
        val = f"{i['close']:,.2f}" if i["close"] is not None else "–"
        chg = f"{i['change']:+,.2f}" if i["change"] is not None else ""
        pct = f"({i['change_pct']:+.2f}%)" if i["change_pct"] is not None else ""
        cells.append(
            f'<span class="dip-tick"><b>{html.escape(i["label"])}</b> <span class="dip-val">{val}</span> '
            f'<span style="color:{c}">{arrow(i["change"])} {chg} {pct}</span></span>'
        )
    as_of = max((i["as_of"] or "" for i in items), default="")
    if as_of:
        cells.append(f'<span class="dip-muted">{html.escape(t("ticker.as_of"))} {html.escape(as_of[:10])}</span>')
    st.html(f'<div class="dip-strip">{"".join(cells)}</div>')


CSS = """
<style>
/* ---- layout ---- */
[data-testid="stMainBlockContainer"] { padding-top: 4.2rem !important; padding-bottom: 3rem !important; max-width: 1500px; }
h1 { font-weight: 800; letter-spacing: -0.01em; }

/* ---- index ticker strip ---- */
.dip-strip {
  display: flex; gap: 1.4rem; align-items: center; flex-wrap: nowrap; overflow-x: auto; white-space: nowrap;
  padding: .45rem .9rem; margin: 0 0 .6rem 0; border-radius: .6rem; font-size: .92rem;
  border: 1px solid rgba(128,128,128,.22); background: rgba(22,160,106,.06);
  scrollbar-width: thin;
}
.dip-tick b { letter-spacing: .03em; }
.dip-val { font-variant-numeric: tabular-nums; font-weight: 600; }
.dip-muted { opacity: .65; font-size: .85rem; }

/* ---- metric cards ---- */
[data-testid="stMetric"] {
  border: 1px solid rgba(128,128,128,.22); border-radius: .7rem; padding: .7rem .9rem;
  background: rgba(128,128,128,.04);
}
[data-testid="stMetricValue"] { font-variant-numeric: tabular-nums; }

/* ---- tables ---- */
[data-testid="stDataFrame"] { border-radius: .6rem; }

/* ---- sidebar ---- */
[data-testid="stSidebarNav"] [data-testid="stNavSectionHeader"] { text-transform: uppercase; letter-spacing: .06em; font-size: .72rem; }
.dip-foot { font-size: .75rem; opacity: .7; line-height: 1.35; }

/* ---- phones and small tablets ---- */
@media (max-width: 640px) {
  [data-testid="stMainBlockContainer"] { padding: 3.8rem .7rem 2.5rem .7rem !important; }
  h1 { font-size: 1.55rem !important; }
  h2 { font-size: 1.25rem !important; }
  h3 { font-size: 1.08rem !important; }
  .dip-strip { font-size: .82rem; gap: .9rem; padding: .4rem .6rem; }
  [data-testid="stMetric"] { padding: .5rem .6rem; }
  [data-testid="stMetricValue"] { font-size: 1.25rem !important; }
  [data-testid="stMetricLabel"] p { font-size: .78rem !important; }
  /* let horizontal blocks wrap two per row instead of squeezing six metrics into one */
  [data-testid="stHorizontalBlock"] { flex-wrap: wrap !important; gap: .5rem !important; }
  [data-testid="stHorizontalBlock"] > [data-testid="stColumn"] { min-width: calc(50% - .5rem) !important; flex: 1 1 calc(50% - .5rem) !important; }
  [data-testid="stTabs"] [role="tablist"] { overflow-x: auto; }
}
</style>
"""


def apply() -> None:
    """Logo (sidebar and collapsed), shared CSS and the sidebar footer. Call once per run from the app shell."""
    st.logo(str(LOGO_DARK if is_dark() else LOGO), icon_image=str(ICON), size="large")
    st.html(CSS)


def sidebar_footer() -> None:
    st.sidebar.caption(t("shell.theme_hint"))
    note = t("shell.pages_english")
    if note:
        st.sidebar.caption(note)
    st.sidebar.html(f'<div class="dip-foot"><b>{html.escape(NAME)}</b><br>{html.escape(t("brand.disclaimer"))}</div>')
