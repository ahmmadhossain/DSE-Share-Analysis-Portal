"""English / Bengali labels for the portal's shell: navigation, header, ticker strip and the dashboard.

The analysis pages themselves are still written in English. `t(key)` returns the label in the language picked in the
sidebar (kept in st.session_state for the browser session). A key missing from Bengali falls back to English.
"""

import streamlit as st

LANGS = {"en": "English", "bn": "বাংলা"}
_KEY = "ui_lang"

STRINGS: dict[str, dict[str, str]] = {
    # navigation sections
    "nav.market": {"en": "Market", "bn": "বাজার"},
    "nav.analysis": {"en": "Analysis", "bn": "বিশ্লেষণ"},
    "nav.portfolio": {"en": "My Portfolio", "bn": "আমার পোর্টফোলিও"},
    "nav.ai": {"en": "AI", "bn": "এআই"},
    "nav.admin": {"en": "Admin", "bn": "অ্যাডমিন"},
    # pages
    "page.dashboard": {"en": "Dashboard", "bn": "ড্যাশবোর্ড"},
    "page.overview": {"en": "Market overview", "bn": "বাজারের সারসংক্ষেপ"},
    "page.price_board": {"en": "Price board", "bn": "প্রাইস বোর্ড"},
    "page.sectors": {"en": "Sectors", "bn": "সেক্টর"},
    "page.news": {"en": "News & financials", "bn": "সংবাদ ও আর্থিক তথ্য"},
    "page.stock": {"en": "Stock analysis", "bn": "শেয়ার বিশ্লেষণ"},
    "page.chart": {"en": "DSE chart", "bn": "ডিএসই চার্ট"},
    "page.signals": {"en": "Signals & plan", "bn": "সিগন্যাল ও পরিকল্পনা"},
    "page.screener": {"en": "Screener", "bn": "স্ক্রিনার"},
    "page.top10": {"en": "Top 10 ranking", "bn": "সেরা ১০ র‍্যাঙ্কিং"},
    "page.watchlist": {"en": "Watchlist & portfolio", "bn": "ওয়াচলিস্ট ও পোর্টফোলিও"},
    "page.fund_manager": {"en": "AI fund manager", "bn": "এআই ফান্ড ম্যানেজার"},
    "page.data": {"en": "Data", "bn": "ডেটা"},
    "page.model": {"en": "Model evaluation", "bn": "মডেল মূল্যায়ন"},
    # shell
    "brand.tagline": {
        "en": "Independent multi-timeframe analytics on Dhaka Stock Exchange data",
        "bn": "ঢাকা স্টক এক্সচেঞ্জের ডেটার উপর স্বাধীন মাল্টি-টাইমফ্রেম বিশ্লেষণ",
    },
    "brand.disclaimer": {
        "en": "Not affiliated with Dhaka Stock Exchange PLC. Decision support, not investment advice.",
        "bn": "ঢাকা স্টক এক্সচেঞ্জ পিএলসি-র সাথে সম্পর্কিত নয়। সিদ্ধান্তে সহায়তা মাত্র, বিনিয়োগ পরামর্শ নয়।",
    },
    "shell.language": {"en": "Language", "bn": "ভাষা"},
    "shell.theme_hint": {
        "en": "Light or dark theme: ⋮ menu (top right) → Settings.",
        "bn": "লাইট বা ডার্ক থিম: উপরে ডানে ⋮ মেনু → Settings।",
    },
    "shell.pages_english": {"en": "", "bn": "বিশ্লেষণের পেজগুলোর বিস্তারিত লেখা এখনো ইংরেজিতে।"},
    "ticker.as_of": {"en": "Session", "bn": "সেশন"},
    "ticker.unavailable": {"en": "Index data not stored yet", "bn": "সূচকের ডেটা এখনো নেই"},
    # dashboard
    "dash.title": {"en": "Market dashboard", "bn": "বাজার ড্যাশবোর্ড"},
    "dash.caption": {
        "en": "The last DSE session at a glance: indices, breadth, top movers, sectors and the latest company news.",
        "bn": "শেষ ডিএসই সেশন এক নজরে: সূচক, বাজারের গতি, সেরা উত্থান-পতন, সেক্টর আর কোম্পানির সর্বশেষ সংবাদ।",
    },
    "dash.indices": {"en": "Indices", "bn": "সূচক"},
    "dash.breadth": {"en": "Market breadth", "bn": "বাজারের গতি"},
    "dash.advancers": {"en": "Advancers", "bn": "বেড়েছে"},
    "dash.decliners": {"en": "Decliners", "bn": "কমেছে"},
    "dash.unchanged": {"en": "Unchanged", "bn": "অপরিবর্তিত"},
    "dash.turnover": {"en": "Turnover (BDT mn)", "bn": "লেনদেন (মিলিয়ন টাকা)"},
    "dash.traded": {"en": "Shares traded", "bn": "লেনদেন হওয়া শেয়ার"},
    "dash.gainers": {"en": "Top gainers", "bn": "সেরা উত্থান"},
    "dash.losers": {"en": "Top losers", "bn": "সেরা পতন"},
    "dash.heatmap": {"en": "Sector heatmap", "bn": "সেক্টর হিটম্যাপ"},
    "dash.heatmap_caption": {
        "en": "Tile size is turnover, colour is the sector's average change.",
        "bn": "টাইলের আকার লেনদেন, রং সেক্টরের গড় পরিবর্তন।",
    },
    "dash.news": {"en": "Latest news", "bn": "সর্বশেষ সংবাদ"},
    "dash.no_news": {
        "en": "No company news stored yet. It is fetched from www.dse.com.bd on the News & financials page.",
        "bn": "এখনো কোনো সংবাদ নেই। সংবাদ ও আর্থিক তথ্য পেজ থেকে www.dse.com.bd থেকে আনা হয়।",
    },
    "dash.more_movers": {"en": "All movers →", "bn": "সব উত্থান-পতন →"},
    "dash.more_sectors": {"en": "All sectors →", "bn": "সব সেক্টর →"},
    "dash.more_news": {"en": "All news →", "bn": "সব সংবাদ →"},
    "dash.no_data": {
        "en": "No DSE data yet. Open Admin → Data and import dse_data.csv (the backend also does this on first start).",
        "bn": "এখনো ডিএসই ডেটা নেই। অ্যাডমিন → ডেটা পেজে গিয়ে dse_data.csv ইমপোর্ট করুন।",
    },
    "col.code": {"en": "Code", "bn": "কোড"},
    "col.close": {"en": "Close", "bn": "শেষ দর"},
    "col.change_pct": {"en": "Change %", "bn": "পরিবর্তন %"},
    "col.turnover": {"en": "Turnover (BDT mn)", "bn": "লেনদেন (মি. টাকা)"},
    "col.date": {"en": "Date", "bn": "তারিখ"},
    "col.title": {"en": "Headline", "bn": "শিরোনাম"},
}


def lang() -> str:
    return st.session_state.get(_KEY, "en")


def t(key: str) -> str:
    entry = STRINGS.get(key)
    if entry is None:
        return key
    return entry.get(lang()) or entry["en"]


def language_switch() -> None:
    """Sidebar control to switch between English and Bengali; kept for the browser session."""
    st.session_state.setdefault(_KEY, "en")
    st.sidebar.segmented_control(
        t("shell.language"),
        list(LANGS),
        format_func=LANGS.get,
        key=_KEY,
        required=True,
        width="stretch",
    )
