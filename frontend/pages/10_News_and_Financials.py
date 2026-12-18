import lwchart
import pandas as pd
import streamlit as st
from api import ApiError, call, guard, tickers_with_banner
from auth import require_login
from charts import event_study_bars, fundamentals_chart
from tv_charts import add_event_markers, interactive_chart

st.set_page_config(page_title="News & Financials", page_icon="📰", layout="wide")
require_login()
st.title("News & Financials")
st.caption(
    "Company announcements, financial results and dividends from www.dse.com.bd, set against the share's own price and volume. "
    "Kept current automatically: the DSE news feed is checked every 30 minutes in market hours and every company page once a day."
)
st.warning(
    "Correlation is not causation: a price move around an announcement can come from other news, the whole market or thin "
    "trading, and past reactions do not predict future ones. Decision support only, not investment advice.",
    icon="⚠️",
)

data = tickers_with_banner()
if not data:
    st.stop()
if not data["tickers"]:
    st.info("No DSE data yet. Open the **Data** page and import dse_data.csv.")
    st.stop()


# ----------------------------------------------------------------------------------------------- status sidebar
def ts(v):
    return v[:16] if v else "never"


status = guard(call, "GET", "/api/v1/news/status", timeout=20)
with st.sidebar:
    st.markdown("**Company news & financials**")
    if status:
        jobs = status["jobs"]
        st.caption(
            f"{status['news_items']:,} announcements for {status['news_symbols']} codes · "
            f"{status['companies_read']} of {status['universe']} company pages read"
        )
        poll, full = jobs.get("poll") or {}, jobs.get("refresh") or {}
        st.caption(f"News feed checked: **{ts(poll.get('finished_at'))}** · company pages: **{ts(status['last_company_read_at'])}**")
        if status["schedule"]:
            st.caption(
                f"Next feed check {ts(status['schedule']['next_poll'])[11:]} · next full pass {ts(status['schedule']['next_refresh'])}"
            )
        else:
            st.caption("Automatic updates are off (NEWS_AUTO_UPDATE=false).")
        if status["running"]["running"]:
            st.info(f"Updating… {status['running']['message']}")
        for name, j in jobs.items():
            if j.get("status") in ("failed", "partial"):
                st.error(f"Last {name} {j['status']}: {j['message']}")
        if status["companies_failed"]:
            st.caption(f"{status['companies_failed']} company page(s) could not be read last time; the stored data is kept.")

labels = {t["symbol"]: f"{t['symbol']}  ·  {t.get('name') or t['sector'] or 'Unknown sector'}" for t in data["tickers"]}
symbols = list(labels)
wanted = st.query_params.get("symbol", "BDCOM")
c1, c2, c3 = st.columns([3, 2, 2])
symbol = c1.selectbox("Share (type to search)", symbols, index=symbols.index(wanted) if wanted in symbols else 0, format_func=labels.get)
st.query_params["symbol"] = symbol
history = c2.selectbox("Chart history", ["1 year", "2 years", "3 years", "5 years"], index=1)
with c3:
    st.write("")
    b1, b2 = st.columns(2)
    disabled = bool(status and status["running"]["running"])
    if b1.button("🔄 Company", use_container_width=True, disabled=disabled, help=f"Read {symbol}'s DSE company page now"):
        if guard(call, "POST", "/api/v1/news/refresh", json={"symbols": [symbol], "force": True}):
            st.toast(f"Reading {symbol}'s DSE page in the background. Reload in a few seconds.")
            st.cache_data.clear()
    if b2.button("📰 Feed", use_container_width=True, disabled=disabled, help="Check the DSE market news feed now (one request)"):
        if guard(call, "POST", "/api/v1/news/refresh", json={"latest_only": True}):
            st.toast("Checking the DSE news feed in the background.")
            st.cache_data.clear()

HORIZONS = [1, 3, 5, 10]


@st.cache_data(ttl=120, show_spinner=False)
def get(path: str, params: tuple = (), stamp=None):  # stamp (last news write) busts the cache after an update
    return call("GET", path, params=list(params), timeout=180)


stamp = (status or {}).get("last_news_stored_at"), (status or {}).get("last_company_read_at"), data.get("last_date")
try:
    with st.spinner("Loading…"):
        events = get(f"/api/v1/company/{symbol}/events", tuple(("horizons", h) for h in HORIZONS), stamp)
        years = int(history.split()[0])
        chart = get(f"/api/v1/chart/{symbol}", (("limit", years * 245), ("engine", False)), stamp)
except ApiError as exc:
    st.error(str(exc))
    st.stop()
try:
    fin = get(f"/api/v1/company/{symbol}/financials", (), stamp)
except ApiError:
    fin = None

ev = events["events"]
TYPE_LABELS = {
    "earnings": "Earnings",
    "dividend": "Dividend declaration",
    "corporate_action": "Record date / spot / disbursement",
    "agm": "AGM / EGM",
    "board_meeting": "Board meeting",
    "rating": "Credit rating",
    "price_sensitive": "Other price-sensitive",
    "notice": "Other notice",
}
if not ev:
    st.info(
        f"No announcements stored for {symbol} yet. They arrive with the next automatic update, or press **🔄 Company** "
        "to read its DSE page now."
    )

tab_chart, tab_react, tab_fin, tab_study, tab_feed = st.tabs(
    ["Timeline on the chart", "Price reactions", "Financials", "Event study (all shares)", "Latest market news"]
)

# ------------------------------------------------------------------------------------------------------- timeline
with tab_chart:
    shown_types = st.multiselect(
        "Announcement types on the chart",
        list(TYPE_LABELS),
        default=[t for t in TYPE_LABELS if t not in ("notice", "corporate_action", "board_meeting")],
        format_func=TYPE_LABELS.get,
    )
    spec = interactive_chart(chart, {"volume", "ema"})
    add_event_markers(spec, chart, [e for e in ev if e["event_type"] in shown_types], TYPE_LABELS)
    lwchart.render(spec, key="news_chart", filename=f"{symbol}_events")
    st.caption(
        "Markers sit above the first session that could react to each announcement (the next one when it was published after the "
        "14:30 close). Letter = type (E earnings, D dividend, C record date, A AGM, B board meeting, R rating, P other "
        "price-sensitive, N notice), colour = keyword sentiment: green positive, red negative, grey neutral. Move the crosshair "
        "onto a marked candle for the titles and the 5-day abnormal return."
    )
    timeline = [e for e in ev if e["event_type"] in shown_types]
    for e in timeline[:40]:
        badge = {"positive": "🟢", "negative": "🔴"}.get(e.get("sentiment_label"), "⚪")
        when = e["published_date"] + (f" {e['published_time']}" if e.get("published_time") else "")
        with st.expander(f"{badge} {when} · {TYPE_LABELS.get(e['event_type'], e['event_type'])} · {e['title']}"):
            st.write(e.get("body") or "")
            facts = {
                "Record date": e.get("record_date"),
                "Cash dividend %": e.get("cash_dividend_pct"),
                "Stock dividend %": e.get("stock_dividend_pct"),
                "EPS (period)": e.get("eps"),
                "EPS (comparable period)": e.get("eps_prev"),
                "NAV per share": e.get("nav"),
            }
            facts = {k: v for k, v in facts.items() if v is not None}
            if facts:
                st.caption("Read from the text: " + " · ".join(f"{k} {v}" for k, v in facts.items()))
            if e.get("status") == "ok":
                st.caption(
                    f"Reaction from {e['day0']}: 1 day {e.get('car_1')}%, 5 days {e.get('car_5')}% abnormal; "
                    f"volume x{e.get('abvol_5')} of normal; run-up before {e.get('runup')}%."
                )

# -------------------------------------------------------------------------------------------- reactions per event
with tab_react:
    st.markdown(
        f"Abnormal return = the share's return minus the market's ({events['market_proxy']}), added up from day 0. "
        "Abnormal volume = average volume after the event ÷ its average over trading days −60…−6. "
        "t = abnormal return ÷ (normal daily volatility × √days); |t| ≥ 2 is unusual for this share."
    )
    pick = st.multiselect(
        "Types", list(TYPE_LABELS), default=[t for t in TYPE_LABELS if t != "notice"], format_func=TYPE_LABELS.get, key="rt"
    )
    rows = [e for e in ev if e["event_type"] in pick]
    if rows:
        df = pd.DataFrame(rows)
        cols = {
            "published_date": "Date",
            "published_time": "Time",
            "event_type": "Type",
            "title": "Announcement",
            "sentiment_label": "Sentiment",
            "day0": "Day 0",
            "runup": "Run-up −5…−1 %",
            **{f"car_{h}": f"Abn. {h}d %" for h in HORIZONS},
            **{f"ret_{h}": f"Raw {h}d %" for h in (5,)},
            "abvol_1": "Vol ×1d",
            "abvol_5": "Vol ×5d",
            "t_5": "t (5d)",
            "status": "Status",
        }
        df = df[[c for c in cols if c in df]].rename(columns=cols)
        df["Type"] = df["Type"].map(TYPE_LABELS)
        st.dataframe(df, hide_index=True, use_container_width=True, height=min(600, 40 + 35 * len(df)))
    else:
        st.info("No announcements of these types.")

    st.subheader(f"Event study for {symbol}")
    if events["by_type"]:
        st.plotly_chart(event_study_bars(events["by_type"], HORIZONS), use_container_width=True)

        def table(summary):
            out = []
            for g in summary:
                row = {"Group": g["label"], "Events": g["events"]}
                for h in HORIZONS:
                    s = g["horizons"][str(h)]
                    row[f"Mean {h}d %"] = s["mean_car"]
                    row[f"Positive {h}d %"] = s["pct_positive"]
                row["t (5d)"] = g["horizons"]["5"]["t_stat"]
                row["Vol × (5d)"] = g["horizons"]["5"]["mean_abnormal_volume"]
                out.append(row)
            return pd.DataFrame(out)

        st.dataframe(table(events["by_type"]), hide_index=True, use_container_width=True)
        l, r = st.columns(2)
        with l:
            st.markdown("**Results: EPS up vs down** (against the comparable period)")
            if events["earnings_by_eps_change"]:
                st.dataframe(table(events["earnings_by_eps_change"]), hide_index=True, use_container_width=True)
            else:
                st.caption("No results with both EPS figures yet.")
        with r:
            st.markdown("**By keyword sentiment**")
            st.dataframe(table(events["by_sentiment"]), hide_index=True, use_container_width=True)
        st.caption(
            "With a handful of events per share these averages are noisy; the market-wide tab pools every share. "
            "Sentiment is a simple, transparent keyword score (EPS change for results), not a language model."
        )
    else:
        st.info("No announcement has enough price history around it yet.")

# ----------------------------------------------------------------------------------------------------- financials
with tab_fin:
    if not fin:
        st.info(f"No financial data for {symbol} yet. Press **🔄 Company** to read its DSE page now.")
    else:
        p, cur = fin["profile"], fin["current"]
        m = st.columns(6)
        m[0].metric(f"Price ({cur['price_date']})", cur["price"])
        m[1].metric("EPS (latest audited)", p.get("eps"))
        m[2].metric("NAV per share", p.get("nav"))
        m[3].metric("P/E (our price)", cur["pe"], help="Latest stored close ÷ latest audited EPS")
        m[4].metric("P/B", cur["pb"], help="Latest stored close ÷ NAV per share")
        m[5].metric("Dividend yield %", cur["dividend_yield_pct"], help="Last cash dividend × face value ÷ latest close")
        fr = fin.get("freshness") or {}
        st.caption(
            f"{p.get('name') or symbol} · {p.get('sector') or ''} · category {p.get('category') or '–'} · year end {p.get('year_end') or '–'} · "
            f"DSE figures as of {p.get('as_of') or '–'} · page read {ts(fr.get('last_success'))}"
            + (f" (last attempt failed: {fr.get('message')})" if fr.get("status") == "failed" else "")
        )
        if fin["annual"]:
            st.plotly_chart(fundamentals_chart(fin["annual"]), use_container_width=True)
            adf = pd.DataFrame(fin["annual"]).rename(
                columns={
                    "year": "Year",
                    "fy_end": "Year end",
                    "eps": "EPS",
                    "nav": "NAV",
                    "profit_mn": "Profit (mn Tk)",
                    "pe_dse": "P/E (DSE)",
                    "dividend": "Dividend",
                    "dividend_yield": "Yield %",
                    "price_fy_end": "Price at year end",
                    "eps_growth_pct": "EPS growth %",
                    "price_return_fy_pct": "Price change in year %",
                    "price_return_next_12m_pct": "Price change next 12m %",
                }
            )
            st.dataframe(adf.iloc[::-1], hide_index=True, use_container_width=True)
            cr = fin["correlation"]
            st.caption(
                f"EPS growth vs price change in the same year: r = {cr['eps_growth_vs_fy_return']['r']} "
                f"(n={cr['eps_growth_vs_fy_return']['n']}); vs the next 12 months: r = {cr['eps_growth_vs_next_12m_return']['r']} "
                f"(n={cr['eps_growth_vs_next_12m_return']['n']}). {cr['note']} {fin['price_note']}"
            )
        l, r = st.columns(2)
        with l:
            st.markdown("**Dividends**")
            if fin["dividends"]:
                st.dataframe(
                    pd.DataFrame(fin["dividends"])[["year", "cash_pct", "stock_pct", "yield_pct", "rights"]].rename(
                        columns={"year": "Year", "cash_pct": "Cash %", "stock_pct": "Stock %", "yield_pct": "Yield %", "rights": "Rights"}
                    ),
                    hide_index=True,
                    use_container_width=True,
                )
            else:
                st.caption("None recorded.")
        with r:
            st.markdown("**Results announced** (EPS vs the comparable period)")
            q = fin["results_from_announcements"]
            if q:
                qdf = (
                    pd.DataFrame(q)
                    .iloc[::-1]
                    .rename(
                        columns={"published_date": "Date", "title": "Announcement", "eps": "EPS", "eps_prev": "Comparable", "nav": "NAV"}
                    )
                )
                st.dataframe(qdf, hide_index=True, use_container_width=True)
            else:
                st.caption("No results announcements stored yet.")
        if fin.get("interim") and fin["interim"].get("rows"):
            with st.expander("Interim figures as published by DSE"):
                st.dataframe(pd.DataFrame(fin["interim"]["rows"]), hide_index=True, use_container_width=True)
        if fin.get("share_pattern"):
            with st.expander("Shareholding pattern"):
                st.dataframe(
                    pd.DataFrame([{"Date": s["date"], **s["pattern"]} for s in fin["share_pattern"]]),
                    hide_index=True,
                    use_container_width=True,
                )

# ------------------------------------------------------------------------------------------- market-wide event study
with tab_study:
    s1, s2 = st.columns([3, 1])
    study_types = s1.multiselect(
        "Announcement types",
        [t for t in TYPE_LABELS if t != "notice"],
        default=["earnings", "dividend", "price_sensitive", "rating"],
        format_func=TYPE_LABELS.get,
    )
    years_back = s2.selectbox("Since", [1, 2, 3], index=1, format_func=lambda y: f"{y} year{'s' if y > 1 else ''} ago")
    since = (pd.Timestamp.today() - pd.DateOffset(years=years_back)).date().isoformat()
    if study_types:
        try:
            with st.spinner("Measuring every stored announcement…"):
                study = get(
                    "/api/v1/events/study",
                    tuple([("since", since)] + [("event_type", t) for t in study_types] + [("horizons", h) for h in HORIZONS]),
                    stamp,
                )
        except ApiError as exc:
            st.error(str(exc))
            study = None
        if study:
            st.caption(
                f"{study['events_measured']:,} of {study['events']:,} announcements from {study['symbols']} shares since {study['since']} "
                f"could be measured · market: {study['market_proxy']}"
            )
            if study["by_type"]:
                st.plotly_chart(event_study_bars(study["by_type"], HORIZONS), use_container_width=True)
                st.dataframe(
                    pd.DataFrame(
                        [
                            {
                                "Type": g["label"],
                                "Events": g["events"],
                                **{f"Mean {h}d %": g["horizons"][str(h)]["mean_car"] for h in HORIZONS},
                                **{f"Median {h}d %": g["horizons"][str(h)]["median_car"] for h in (5,)},
                                "Positive 5d %": g["horizons"]["5"]["pct_positive"],
                                "t (5d)": g["horizons"]["5"]["t_stat"],
                                "Significant (5d)": g["horizons"]["5"]["significant"],
                                "Vol × (1d)": g["horizons"]["1"]["mean_abnormal_volume"],
                            }
                            for g in study["by_type"]
                        ]
                    ),
                    hide_index=True,
                    use_container_width=True,
                )
                l, r = st.columns(2)
                with l:
                    st.markdown("**Results: EPS up vs down**")
                    if study["earnings_by_eps_change"]:
                        st.plotly_chart(event_study_bars(study["earnings_by_eps_change"], HORIZONS), use_container_width=True)
                with r:
                    st.markdown("**By keyword sentiment**")
                    if study["by_sentiment"]:
                        st.plotly_chart(event_study_bars(study["by_sentiment"], HORIZONS), use_container_width=True)
                g, f = st.columns(2)
                h = HORIZONS[-1]
                g.markdown(f"**Largest {h}-day abnormal gains**")
                g.dataframe(pd.DataFrame(study["largest_gains"]), hide_index=True, use_container_width=True)
                f.markdown(f"**Largest {h}-day abnormal falls**")
                f.dataframe(pd.DataFrame(study["largest_falls"]), hide_index=True, use_container_width=True)
                st.caption("Significant = |t| ≥ 1.96 over at least 5 events (cross-sectional t of the mean). " + study["disclaimer"])
            else:
                st.info("No announcements of these types with enough price history yet.")

# -------------------------------------------------------------------------------------------------- market feed
with tab_feed:
    f1, f2, f3 = st.columns([2, 2, 1])
    feed_types = f1.multiselect(
        "Types",
        list(TYPE_LABELS),
        default=[t for t in TYPE_LABELS if t not in ("notice", "corporate_action")],
        format_func=TYPE_LABELS.get,
        key="ft",
    )
    search = f2.text_input("Search title, text or code", "")
    only = f3.selectbox("Sentiment", ["any", "positive", "negative", "neutral"])
    params = [("limit", 300)] + [("event_type", t) for t in feed_types]
    if search.strip():
        params.append(("search", search.strip()))
    if only != "any":
        params.append(("sentiment", only))
    feed = guard(get, "/api/v1/news", tuple(params), stamp)
    if feed:
        st.caption(f"{feed['returned']} of {feed['count']:,} matching announcements · {feed['sentiment_note']}")
        if feed["items"]:
            fdf = pd.DataFrame(feed["items"])[
                ["published_date", "published_time", "symbol", "event_type", "title", "sentiment_label", "body"]
            ]
            fdf["event_type"] = fdf["event_type"].map(TYPE_LABELS)
            st.dataframe(
                fdf.rename(
                    columns={
                        "published_date": "Date",
                        "published_time": "Time",
                        "symbol": "Code",
                        "event_type": "Type",
                        "title": "Announcement",
                        "sentiment_label": "Sentiment",
                        "body": "Text",
                    }
                ),
                hide_index=True,
                use_container_width=True,
                height=600,
            )

st.caption(events["disclaimer"] + " Source: public company pages and news feed of www.dse.com.bd.")
