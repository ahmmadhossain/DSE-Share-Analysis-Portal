"""App shell: brand, sign-in, grouped navigation, language switch and the index ticker strip, then the selected page.

Run with `streamlit run app.py`. Every page lives in pages/ and is listed here; Streamlit's automatic page list is
replaced by these sections (Market, Analysis, My Portfolio, AI, Admin).
"""

import brand
import streamlit as st
from auth import require_login
from i18n import language_switch, t

st.set_page_config(page_title=brand.NAME, page_icon=str(brand.FAVICON), layout="wide", initial_sidebar_state="auto")
brand.apply()
require_login()
language_switch()


def page(path: str, key: str, icon: str, slug: str, default: bool = False) -> st.Page:
    return st.Page(f"pages/{path}", title=t(key), icon=icon, url_path=slug, default=default)


sections = {
    t("nav.market"): [
        page("home_dashboard.py", "page.dashboard", ":material/space_dashboard:", "dashboard", default=True),
        page("4_Market_Overview.py", "page.overview", ":material/monitoring:", "market"),
        page("8_Price_Board.py", "page.price_board", ":material/table_view:", "price-board"),
        page("5_Sectors.py", "page.sectors", ":material/grid_view:", "sectors"),
        page("10_News_and_Financials.py", "page.news", ":material/newspaper:", "news"),
    ],
    t("nav.analysis"): [
        page("0_Stock_Analysis.py", "page.stock", ":material/query_stats:", "analysis"),
        page("9_Chart.py", "page.chart", ":material/candlestick_chart:", "chart"),
        page("1_Signals_and_Portfolio.py", "page.signals", ":material/radar:", "signals"),
        page("6_Screener.py", "page.screener", ":material/filter_alt:", "screener"),
        page("12_Top_10_Ranking.py", "page.top10", ":material/leaderboard:", "top-10"),
    ],
    t("nav.portfolio"): [
        page("7_Watchlist_and_Portfolio.py", "page.watchlist", ":material/account_balance_wallet:", "portfolio"),
    ],
    t("nav.ai"): [
        page("11_AI_Fund_Manager.py", "page.fund_manager", ":material/psychology:", "ai-fund-manager"),
    ],
    t("nav.admin"): [
        page("2_Data.py", "page.data", ":material/database:", "data"),
        page("3_Model.py", "page.model", ":material/model_training:", "model"),
    ],
}

current = st.navigation(sections, position="sidebar", expanded=True)
st.set_page_config(page_title=f"{current.title} · {brand.NAME}", page_icon=str(brand.FAVICON), layout="wide")
brand.ticker_strip()
brand.sidebar_footer()
current.run()
