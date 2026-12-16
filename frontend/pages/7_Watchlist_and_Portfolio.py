from datetime import date

import pandas as pd
import streamlit as st
from api import call, guard, tickers_with_banner
from auth import require_login

st.set_page_config(page_title="Watchlist & Portfolio", page_icon="💼", layout="wide")
require_login()
st.title("Watchlist and portfolio tracker")
st.caption(
    "Keep an eye on shares and record your own buys and sells. Profit and loss use the average-cost method and the latest stored DSE close."
)
data = tickers_with_banner()
if not data:
    st.stop()
symbols = [t["symbol"] for t in data["tickers"]]

tab_watch, tab_port = st.tabs(["Watchlist", "Portfolio"])

with tab_watch:
    lists = (guard(call, "GET", "/api/v1/watchlist") or {}).get("lists") or ["default"]
    c1, c2 = st.columns([2, 1])
    list_name = c1.selectbox("List", lists + ["+ new list"], key="wl")
    if list_name == "+ new list":
        list_name = c2.text_input("New list name", "my list").strip() or "default"
    wl = guard(call, "GET", "/api/v1/watchlist", params={"list_name": list_name})
    with st.form("add_watch", clear_on_submit=True):
        a1, a2, a3 = st.columns([2, 3, 1])
        sym = a1.selectbox("Share", symbols)
        note = a2.text_input("Note (optional)")
        if a3.form_submit_button("Add", type="primary"):
            if guard(call, "POST", "/api/v1/watchlist", json={"symbol": sym, "list_name": list_name, "note": note or None}):
                st.rerun()
    if wl and wl["items"]:
        df = pd.DataFrame(wl["items"])
        cols = [
            c
            for c in [
                "symbol",
                "sector",
                "close",
                "change_pct",
                "rsi14",
                "rel_volume",
                "pct_from_52w_high",
                "ret_30d",
                "signal",
                "note",
                "added_at",
            ]
            if c in df
        ]
        st.dataframe(
            df[cols],
            hide_index=True,
            use_container_width=True,
            column_config={
                "symbol": "Code",
                "close": st.column_config.NumberColumn("Close", format="%.2f"),
                "change_pct": st.column_config.NumberColumn("Change %", format="%+.2f%%"),
                "rsi14": st.column_config.NumberColumn("RSI 14", format="%.0f"),
                "rel_volume": st.column_config.NumberColumn("Vol / 20d avg", format="%.1fx"),
                "pct_from_52w_high": st.column_config.NumberColumn("From 52w high", format="%+.1f%%"),
                "ret_30d": st.column_config.NumberColumn("30-day return", format="%+.1f%%"),
                "signal": "Last signal",
            },
        )
        r1, r2 = st.columns([2, 1])
        gone = r1.selectbox("Remove", [i["symbol"] for i in wl["items"]], key="rm_watch")
        if r2.button("Remove from list"):
            guard(call, "DELETE", f"/api/v1/watchlist/{gone}", params={"list_name": list_name})
            st.rerun()
    else:
        st.info("This watchlist is empty. Add a share above, or from the main page.")

with tab_port:
    h0 = guard(call, "GET", "/api/v1/holdings") or {}
    names = h0.get("portfolios") or ["default"]
    c1, c2 = st.columns([2, 1])
    pname = c1.selectbox("Portfolio", names + ["+ new portfolio"], key="pf")
    if pname == "+ new portfolio":
        pname = c2.text_input("New portfolio name", "long term").strip() or "default"
    h = guard(call, "GET", "/api/v1/holdings", params={"portfolio_name": pname})

    with st.expander("Record a buy or sell", expanded=not (h and h["positions"])):
        with st.form("trade", clear_on_submit=True):
            t1, t2, t3, t4, t5, t6 = st.columns([2, 1, 1, 1, 1, 1])
            t_sym = t1.selectbox("Share", symbols, key="t_sym")
            side = t2.radio("Side", ["buy", "sell"])
            qty = t3.number_input("Quantity", min_value=1, value=100, step=10)
            price = t4.number_input("Price (BDT)", min_value=0.1, value=10.0, step=0.1, format="%.2f")
            fees = t5.number_input("Fees (BDT)", min_value=0.0, value=0.0, step=10.0)
            day = t6.date_input("Date", value=date.today(), max_value=date.today())
            if st.form_submit_button("Save trade", type="primary"):
                body = {
                    "symbol": t_sym,
                    "side": side,
                    "quantity": qty,
                    "price": price,
                    "fees": fees,
                    "trade_date": day.isoformat(),
                    "portfolio_name": pname,
                }
                if guard(call, "POST", "/api/v1/trades", json=body):
                    st.rerun()

    if h and h["positions"]:
        t = h["totals"]
        m1, m2, m3, m4, m5 = st.columns(5)
        m1.metric("Market value (BDT)", f"{t['market_value']:,.0f}")
        m2.metric("Cost (BDT)", f"{t['cost_basis']:,.0f}")
        m3.metric(
            "Unrealised P/L (BDT)",
            f"{t['unrealized_pl']:,.0f}",
            f"{t['unrealized_pl_pct']:+.2f}%" if t["unrealized_pl_pct"] is not None else None,
        )
        m4.metric("Realised P/L (BDT)", f"{t['realized_pl']:,.0f}")
        m5.metric("Change in last session (BDT)", f"{t['day_change']:,.0f}")
        st.dataframe(
            pd.DataFrame(h["positions"]),
            hide_index=True,
            use_container_width=True,
            column_config={
                "symbol": "Code",
                "quantity": st.column_config.NumberColumn("Shares", format="%,.0f"),
                "avg_cost": st.column_config.NumberColumn("Avg cost", format="%.2f"),
                "cost_basis": st.column_config.NumberColumn("Cost", format="%,.0f"),
                "last_close": st.column_config.NumberColumn("Last close", format="%.2f"),
                "market_value": st.column_config.NumberColumn("Value", format="%,.0f"),
                "unrealized_pl": st.column_config.NumberColumn("Unrealised P/L", format="%,.0f"),
                "unrealized_pl_pct": st.column_config.NumberColumn("P/L %", format="%+.2f%%"),
                "day_change": st.column_config.NumberColumn("Day change", format="%,.0f"),
                "realized_pl": st.column_config.NumberColumn("Realised P/L", format="%,.0f"),
                "weight_pct": st.column_config.NumberColumn("Weight", format="%.1f%%"),
            },
        )
        st.caption(
            "Bonus and rights issues recorded by the DSE updater are applied to your trades automatically, "
            "so quantities and average cost are shown in today's terms."
        )
    elif h:
        st.info("No open positions in this portfolio yet.")
    if h and h["closed"]:
        st.subheader("Closed positions")
        st.dataframe(pd.DataFrame(h["closed"]), hide_index=True, use_container_width=True)

    trades = (guard(call, "GET", "/api/v1/trades", params={"portfolio_name": pname}) or {}).get("trades") or []
    if trades:
        st.subheader("Trade journal")
        st.dataframe(pd.DataFrame(trades), hide_index=True, use_container_width=True)
        d1, d2 = st.columns([2, 1])
        tid = d1.selectbox(
            "Delete a trade",
            [x["id"] for x in trades],
            format_func=lambda i: next(
                f"#{x['id']} {x['trade_date']} {x['side']} {x['quantity']:g} {x['symbol']} @ {x['price']}" for x in trades if x["id"] == i
            ),
        )
        if d2.button("Delete trade"):
            guard(call, "DELETE", f"/api/v1/trades/{tid}")
            st.rerun()
