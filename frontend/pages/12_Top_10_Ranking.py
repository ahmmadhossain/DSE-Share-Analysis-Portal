import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from api import ApiError, call, guard, refresh_sidebar
from auth import require_login

st.set_page_config(page_title="Top 10 Ranking", page_icon="🏆", layout="wide")
require_login()
refresh_sidebar()
st.title("Top 10 ranking")
st.caption(
    "Every evening after the DSE close, our own ranking model orders every eligible share by its expected return next "
    "session relative to the market average. Each list is stored unchanged and judged automatically on the next close."
)
st.warning(
    "**Not investment advice.** This is a statistical ranking for research and decision support. Next-session price moves "
    "are mostly noise, correlation is not causation, and a model that beat the market in the past can fail in the future. "
    "Returns shown before costs unless marked *net*.",
    icon="⚠️",
)


def pct(v, digits: int = 2, sign: bool = False) -> str:
    if v is None or pd.isna(v):
        return "–"
    return f"{v * 100:{'+' if sign else ''}.{digits}f}%"


status = guard(call, "GET", "/api/v1/ranking/status", timeout=30)
if not status:
    st.stop()
running = status["running"]
c1, c2, c3 = st.columns([1, 1, 2])
if c1.button("Make the latest list now", disabled=running["running"], help="Evaluate pending lists, then rank the latest session"):
    with st.spinner("Ranking…"):
        out = guard(call, "POST", "/api/v1/ranking/run", timeout=600)
    if out:
        st.toast(f"List: {out['generate'].get('status')} · evaluated {out['evaluate'].get('evaluated', 0)} picks")
if c2.button(
    "Retrain (walk-forward backtest)",
    disabled=running["running"],
    help="Re-run the 2-year walk-forward backtest and fit a new model; it replaces the current one only if it did better. Takes several minutes.",
):
    if guard(call, "POST", "/api/v1/ranking/train", timeout=30):
        st.toast("Training started in the background. This page shows its progress.")
if running["running"]:
    c3.info(f"Running **{running['job']}**: {running['message']}")
for name, j in (status.get("jobs") or {}).items():
    if j.get("status") == "failed":
        st.error(f"Last {name} job failed at {j.get('finished_at')}: {j.get('message')}")

prod = status.get("production_model")
tab_today, tab_prev, tab_track, tab_bt, tab_models = st.tabs(
    ["Latest list", "Previous result", "Prediction rate", "Backtest", "Model versions"]
)

with tab_today:
    try:
        top = call("GET", "/api/v1/ranking/top10")
    except ApiError as exc:
        st.info(f"No list yet ({exc}). The first model is trained automatically after start-up, or press *Retrain*.")
        top = None
    if top:
        m1, m2, m3 = st.columns(3)
        m1.metric("Prices of", top["as_of"])
        m2.metric("For session", top["for_session"])
        m3.metric("Model", top["model_version"])
        if not top["model_edge_proven"]:
            st.info(
                "The backtest did **not** show a statistically significant edge over random picks, so treat this list as an "
                "experiment, not as a forecast you can rely on.",
                icon="ℹ️",
            )
        rows = []
        for p in top["picks"]:
            plus = [r["label"] for r in p["reasons"] if r["effect"] > 0]
            minus = [r["label"] for r in p["reasons"] if r["effect"] < 0]
            rows.append(
                {
                    "Rank": p["rank"],
                    "Code": p["symbol"],
                    "Sector": p["sector"],
                    "Close": p["close"],
                    "P(beats market)": p["p_beat"],
                    "P(rises)": p["p_up"],
                    "High confidence": p["high_confidence"],
                    "Main reasons": " · ".join(plus) + (f"  (against: {minus[0]})" if minus else ""),
                    "Next-session return": p.get("ret"),
                    "Beat market": None if p.get("beat") is None else bool(p["beat"]),
                }
            )
        df = pd.DataFrame(rows)
        if not top["evaluated"]:
            df = df.drop(columns=["Next-session return", "Beat market"])
        st.dataframe(
            df,
            hide_index=True,
            use_container_width=True,
            column_config={
                "Close": st.column_config.NumberColumn(format="%.2f"),
                "P(beats market)": st.column_config.ProgressColumn(format="%.2f", min_value=0, max_value=1),
                "P(rises)": st.column_config.ProgressColumn(format="%.2f", min_value=0, max_value=1),
                "Next-session return": st.column_config.NumberColumn(format="%.4f"),
            },
        )
        st.caption(
            "Probabilities are calibrated on past out-of-sample data: how often shares ranked this high actually beat the "
            "market average (or rose) next session. Reasons: the features that moved this share's score most."
        )
        with st.expander("Reason details"):
            for p in top["picks"]:
                st.markdown(f"**{p['rank']}. {p['symbol']}**")
                st.dataframe(pd.DataFrame(p["reasons"]), hide_index=True, use_container_width=True)

with tab_prev:
    try:
        prev = call("GET", "/api/v1/ranking/previous")
    except ApiError:
        prev = None
        st.info("No list has been evaluated yet: a list is judged once the next session's prices are in.")
    if prev:
        r = prev["result"]
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("List of / judged on", f"{prev['as_of']} → {r['eval_date']}")
        m2.metric("Beat the market", f"{r['hit_rate'] * 100:.0f}%", help="Share of the picks whose return beat the market average")
        m3.metric("Average return", pct(r["mean_ret"], sign=True))
        m4.metric("Market average", pct(r["market_ret"], sign=True), delta=f"{(r['excess'] or 0) * 100:+.2f} pts vs market")
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "Rank": p["rank"],
                        "Code": p["symbol"],
                        "Return": p["ret"],
                        "vs market": p["excess"],
                        "Beat": bool(p["beat"]),
                        "Traded": bool(p["traded"]),
                    }
                    for p in prev["picks"]
                ]
            ),
            hide_index=True,
            use_container_width=True,
            column_config={
                "Return": st.column_config.NumberColumn(format="%.4f"),
                "vs market": st.column_config.NumberColumn(format="%.4f"),
            },
        )

with tab_track:
    perf = guard(call, "GET", "/api/v1/ranking/performance", timeout=60)
    if perf and perf["lists"]:
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Lists judged", perf["lists"])
        m2.metric(
            "Prediction rate",
            pct(perf["hit_rate"], 1),
            help="Share of all picks that beat the market average next session. A coin flip would score about "
            f"{pct(perf.get('backtest_base_rate'), 0)} (the share of eligible stocks that beat the average in the backtest).",
        )
        m3.metric("Average daily return", pct(perf["mean_ret"], 3, True), delta=f"{(perf['mean_excess'] or 0) * 100:+.3f} pts vs market")
        m4.metric("Days beating the market", pct(perf["days_beating_market"], 0))
        d = pd.DataFrame(perf["daily"])
        fig = go.Figure()
        fig.add_trace(go.Bar(x=d["as_of"], y=d["hit_rate"], name="Daily rate", marker_color="#B8C4D6"))
        fig.add_trace(
            go.Scatter(
                x=d["as_of"], y=d["rolling_hit_rate"], name=f"{perf['rolling_window']}-list average", line=dict(color="#3B6EA5", width=2)
            )
        )
        if perf.get("backtest_base_rate"):
            fig.add_hline(y=perf["backtest_base_rate"], line=dict(dash="dash", color="#888"), annotation_text="random-pick level")
        fig.update_layout(
            height=320, margin=dict(l=10, r=10, t=30, b=10), yaxis_tickformat=".0%", title="Prediction rate (picks beating the market)"
        )
        st.plotly_chart(fig, use_container_width=True)
        fig2 = go.Figure()
        fig2.add_trace(go.Scatter(x=d["as_of"], y=d["cum_ret"], name="Top 10 (before costs)", line=dict(color="#1F5C4A", width=2)))
        fig2.add_trace(go.Scatter(x=d["as_of"], y=d["cum_market"], name="Market average", line=dict(color="#888", width=1.5)))
        fig2.update_layout(height=320, margin=dict(l=10, r=10, t=30, b=10), yaxis_tickformat=".0%", title="Cumulative next-session return")
        st.plotly_chart(fig2, use_container_width=True)
    else:
        st.info("The live track record starts once the first list has been judged on the following session.")

with tab_bt:
    try:
        bt = call("GET", "/api/v1/ranking/backtest", timeout=60)
    except ApiError as exc:
        bt = None
        st.info(f"No backtest yet ({exc}).")
    if bt:
        s = bt["summary"]
        st.markdown(
            f"**Walk-forward, out of sample:** {s['from']} → {s['to']}, {s['days']} sessions, {s['folds']} retrains "
            f"(each on the {s['train_sessions']} sessions before its block, model choice made on past data only). "
            f"Costs assumed: {s['cost_per_side_pct']:.2f}% per side, charged on the part of the list that changes."
        )
        (st.success if s["significant"] else st.warning)(
            "The Top 10 beat random picks with statistical significance (p < 0.05, bootstrap interval above zero)."
            if s["significant"]
            else f"No statistically significant edge: p-value vs random picks {s['p_value_vs_random']:.3f}, 95% interval of the "
            f"daily excess return {pct(s['excess_ci95'][0], 3, True)} to {pct(s['excess_ci95'][1], 3, True)}."
        )
        m = st.columns(5)
        m[0].metric("Prediction rate", pct(s["hit_rate_beat_market"], 1), help=f"Random-pick level: {pct(s['base_rate_beat_market'], 1)}")
        m[1].metric("Picks that rose", pct(s["hit_rate_up"], 1), help=f"Random-pick level: {pct(s['base_rate_up'], 1)}")
        m[2].metric("In the day's top 10%", pct(s["precision_top_decile"], 1), help="Precision@10 against the top decile; random = 10%")
        m[3].metric(
            "Rank IC",
            f"{s['rank_ic_mean']:.3f}" if s["rank_ic_mean"] is not None else "–",
            help=f"Mean daily Spearman correlation; t = {s['rank_ic_t'] or 0:.1f}",
        )
        m[4].metric("Daily turnover", pct(s["avg_turnover"], 0))
        base = pd.DataFrame(
            [
                {"Strategy": "Top 10, before costs", "Avg daily return": s["mean_top_ret"], "Cumulative": s["cum_gross"]},
                {"Strategy": "Top 10, after costs", "Avg daily return": s["mean_net_ret"], "Cumulative": s["cum_net"]},
                {"Strategy": "Top 10, bought at next open", "Avg daily return": s["mean_open_entry_ret"], "Cumulative": None},
                {"Strategy": "Market average (equal weight)", "Avg daily return": s["mean_market_ret"], "Cumulative": s["cum_market"]},
                {"Strategy": "Market (liquidity weighted)", "Avg daily return": s["mean_market_vw_ret"], "Cumulative": None},
                {
                    "Strategy": f"Random 10 ({s.get('days')} days, mean of 1000 trials)",
                    "Avg daily return": s["random_mean"],
                    "Cumulative": None,
                },
                {"Strategy": "Random 10, 95th percentile", "Avg daily return": s["random_p95"], "Cumulative": None},
            ]
            + (
                [{"Strategy": f"DSEX index ({s['dsex_days']} days it covers)", "Avg daily return": s["mean_dsex_ret"], "Cumulative": None}]
                if s.get("dsex_days")
                else []
            )
        )
        st.dataframe(
            base,
            hide_index=True,
            use_container_width=True,
            column_config={
                "Avg daily return": st.column_config.NumberColumn(format="%.5f"),
                "Cumulative": st.column_config.NumberColumn(format="%.4f"),
            },
        )
        d = pd.DataFrame(bt["daily"])
        if not d.empty:
            fig = go.Figure()
            for col, name, color in (
                ("top_ret", "Top 10 before costs", "#1F5C4A"),
                ("net_ret", "Top 10 after costs", "#C98A1B"),
                ("market_ret", "Market average", "#888"),
            ):
                fig.add_trace(go.Scatter(x=d["date"], y=(1 + d[col].fillna(0)).cumprod() - 1, name=name, line=dict(color=color, width=2)))
            fig.update_layout(height=360, margin=dict(l=10, r=10, t=30, b=10), yaxis_tickformat=".0%", title="Backtest: cumulative return")
            st.plotly_chart(fig, use_container_width=True)
            fig_ic = go.Figure(
                go.Scatter(
                    x=d["date"], y=d["ic"].rolling(20, min_periods=5).mean(), name="Rank IC (20-day average)", line=dict(color="#6B4FA0")
                )
            )
            fig_ic.add_hline(y=0, line=dict(color="#888", dash="dash"))
            fig_ic.update_layout(height=260, margin=dict(l=10, r=10, t=30, b=10), title="Rank IC, 20-session average")
            st.plotly_chart(fig_ic, use_container_width=True)
            st.caption(f"Max drawdown after costs: {pct(s['max_drawdown_net'])} (market: {pct(s['max_drawdown_market'])}).")
        if s.get("high_conf_picks"):
            st.caption(
                f"High-confidence picks only: {s['high_conf_picks']} picks, prediction rate {pct(s['high_conf_hit_rate'], 1)}, "
                f"average excess {pct(s['high_conf_mean_excess'], 3, True)} a day."
            )
        with st.expander("Retrains (folds): what each chose"):
            st.dataframe(pd.json_normalize(bt["folds"]), hide_index=True, use_container_width=True)

with tab_models:
    ms = guard(call, "GET", "/api/v1/ranking/models")
    if ms and ms["models"]:
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "Version": m["version"],
                        "Status": m["status"],
                        "Trained on": f"{m['train_from']} → {m['train_to']}",
                        "Model": (m["description"] or {}).get("family"),
                        "Liquidity floor (BDT mn)": (m["description"] or {}).get("liquidity_floor_bdt_mn"),
                        "Backtest prediction rate": (m["metrics"] or {}).get("hit_rate_beat_market"),
                        "Backtest net excess/day": (m["metrics"] or {}).get("mean_net_excess"),
                        "Decision": m["decision"],
                    }
                    for m in ms["models"]
                ]
            ),
            hide_index=True,
            use_container_width=True,
            column_config={
                "Backtest prediction rate": st.column_config.NumberColumn(format="%.3f"),
                "Backtest net excess/day": st.column_config.NumberColumn(format="%.5f"),
            },
        )
        st.caption(
            "A retrained model replaces the current one only when it beats the market average and random picks out of sample "
            "and did at least as well as the current model on the days both backtests cover."
        )
    else:
        st.info("No model trained yet.")
if prod:
    st.caption(f"Production model {prod['version']}: {prod['decision']}")
