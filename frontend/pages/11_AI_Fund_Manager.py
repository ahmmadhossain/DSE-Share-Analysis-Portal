import time

import pandas as pd
import streamlit as st
from api import call, guard, refresh_sidebar
from auth import require_login

st.set_page_config(page_title="AI Fund Manager", page_icon="🧭", layout="wide")
require_login()
st.title("AI fund manager")
st.caption(
    "A language model researches the whole market through the portal's own tools (signals, risk plans, sectors, screener, "
    "company news and financials, your portfolio) and proposes up to three shares to consider, or none."
)
st.warning(
    "**Not investment advice.** The report is written by an AI from the portal's data and can be wrong. Stop-loss and target "
    "come from the rule-based risk engine. You make, and own, every trading decision.",
    icon="⚠️",
)
refresh_sidebar()

status = guard(call, "GET", "/api/v1/fund-manager/status", timeout=30)
if not status:
    st.stop()

RISK = {"low": "🟢 low", "medium": "🟠 medium", "high": "🔴 high"}


def show_report(run: dict) -> None:
    rep = run.get("report") or {}
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Data as of", run.get("as_of") or "-")
    c2.metric("Market risk", RISK.get(rep.get("market_risk"), "-"))
    c3.metric("Model calls", run.get("steps") or 0)
    c4.metric("Cost (USD)", f"{run.get('cost_usd') or 0:.3f}")
    if run["status"] in ("failed", "capped"):
        st.error(f"Run {run['status']}: {run.get('error') or 'no report'}")
        return
    if rep.get("market_view"):
        st.subheader("Market view")
        st.write(rep["market_view"])
    if rep.get("decision") == "no_candidate" or not run.get("picks"):
        st.info(f"**No good candidate today.** {rep.get('no_candidate_reason') or ''}")
    for p in run.get("picks", []):
        ev = p.get("evaluation") or {}
        with st.container(border=True):
            st.markdown(
                f"### {p['rank']}. {p['symbol']}  ·  allocation {p['allocation_pct']:g}%  ·  conviction {'★' * int(p['conviction'] or 1)}"
            )
            m1, m2, m3, m4, m5 = st.columns(5)
            m1.metric("Price on the day", f"{p['entry_price']:.2f}")
            m2.metric("Stop-loss (engine)", f"{p['stop_loss']:.2f}" if p.get("stop_loss") else "-")
            m3.metric("Target (engine)", f"{p['target']:.2f}" if p.get("target") else "-")
            m4.metric("Engine signal", f"{p['engine_action']} · {p['engine_score']:.0f}")
            if ev.get("ret_to_date_pct") is not None:
                m5.metric(
                    "Since then",
                    f"{ev['ret_to_date_pct']:+.2f}%",
                    help=f"{ev.get('days_since', 0)} trading days; outcome: {ev.get('outcome')}",
                )
            st.write(p.get("rationale") or "")
            if p.get("invalidation"):
                st.markdown(f"**Wrong if:** {p['invalidation']}")
            if p.get("evidence"):
                with st.expander("Evidence (from the portal's tools)"):
                    for e in p["evidence"]:
                        st.markdown(f"- {e}")
    if rep.get("watch_next"):
        st.caption("Worth watching next: " + ", ".join(rep["watch_next"]))
    if rep.get("summary"):
        st.markdown(f"**Summary.** {rep['summary']}")
    if rep.get("checks"):
        st.caption("Checks applied by the portal: " + "; ".join(rep["checks"]))
    if run.get("trace"):
        with st.expander(f"Research trace ({len(run['trace'])} tool calls)"):
            st.dataframe(pd.DataFrame(run["trace"]), hide_index=True, use_container_width=True)


tab_run, tab_hist, tab_track = st.tabs(["Today's analysis", "History", "Track record"])

with tab_run:
    if not status["configured"]:
        st.info(
            "The AI fund manager is off. To turn it on, put `LLM_API_KEY`, `LLM_BASE_URL` and `LLM_MODEL` in the server's "
            "`.env` file and restart (see README). The rest of the portal works without it."
        )
    else:
        lim = status["limits"]
        st.caption(
            f"Report by **{status['model']}**, research by **{status['research_model']}**, at {status['provider_host']} · at most {lim['max_steps']} model calls and "
            f"${lim['max_cost_usd']:.2f} per run · {lim['runs_per_hour']} runs per hour · one report per trading day is reused."
        )
        b1, b2 = st.columns([1, 1])
        run_clicked = b1.button("▶️ Run analysis", type="primary", disabled=status["running"], use_container_width=True)
        force = b2.checkbox("Run again even if today is already analysed (costs another run)")
        if run_clicked:
            out = guard(call, "POST", "/api/v1/fund-manager/run", json={"force": force}, timeout=60)
            if out:
                st.session_state["fm_run_id"] = out.get("run_id")
                if out["status"] == "cached":
                    st.toast(out["message"])
                elif out["status"] == "busy":
                    st.toast("A run is already in progress.")
        run_id = st.session_state.get("fm_run_id") or (status.get("last_run") or {}).get("id")
        if run_id:
            run = guard(call, "GET", f"/api/v1/fund-manager/runs/{run_id}", timeout=60)
            if run and run["status"] == "running":
                with st.spinner("Researching the market… this takes one to three minutes."):
                    for _ in range(90):
                        time.sleep(4)
                        run = guard(call, "GET", f"/api/v1/fund-manager/runs/{run_id}", timeout=60)
                        if not run or run["status"] != "running":
                            break
                st.rerun()
            if run:
                show_report(run)
        else:
            st.caption("No analysis yet. Press **Run analysis**.")

with tab_hist:
    hist = guard(call, "GET", "/api/v1/fund-manager/runs", params={"limit": 60}, timeout=30)
    if hist and hist["runs"]:
        df = pd.DataFrame(hist["runs"])
        df["symbols"] = df["symbols"].apply(lambda s: ", ".join(s) if s else "—")
        cols = ["id", "created_at", "as_of", "trigger", "status", "risk_level", "symbols", "steps", "cost_usd", "model"]
        st.dataframe(
            df[cols],
            hide_index=True,
            use_container_width=True,
            column_config={"cost_usd": st.column_config.NumberColumn("Cost (USD)", format="%.4f"), "risk_level": "Market risk"},
        )
        st.caption(f"Total spent on these runs: ${df['cost_usd'].sum():.3f}")
        pick = st.selectbox("Open a past run", df["id"].tolist(), format_func=lambda i: f"Run {i}")
        if pick and st.button("Show this run"):
            st.session_state["fm_run_id"] = int(pick)
            st.rerun()
    else:
        st.caption("No runs yet.")

with tab_track:
    tr = guard(call, "GET", "/api/v1/fund-manager/track-record", timeout=120)
    if tr and tr["picks_evaluated"]:
        st.caption(
            f"{tr['picks_evaluated']} recommendations, measured from the close of the recommendation day. Benchmark: {tr['benchmark']}."
        )
        cols = st.columns(len(tr["horizons"]))
        for col, (h, v) in zip(cols, tr["horizons"].items()):
            col.metric(
                f"After {h}",
                f"{v['hit_rate_pct']:.0f}% up" if v["hit_rate_pct"] is not None else "-",
                f"{v['avg_excess_pct']:+.2f}% vs benchmark" if v["avg_excess_pct"] is not None else None,
                help=f"{v['n']} picks · average return {v['avg_return_pct']}% · benchmark {v['avg_benchmark_pct']}%",
            )
        o = tr["outcomes"]
        st.caption(
            f"Within 10 trading days: target first {o['target_first']}, stop first {o['stop_first']}, neither {o['neither_in_10d']}, "
            f"still open {o['pending']}."
        )
        rows = []
        for p in tr["picks"]:
            e = p["evaluation"]
            r = e.get("returns") or {}
            rows.append(
                {
                    "as_of": p["as_of"],
                    "symbol": p["symbol"],
                    "entry": p["entry_price"],
                    "1d %": (r.get("1") or {}).get("ret_pct"),
                    "5d %": (r.get("5") or {}).get("ret_pct"),
                    "10d %": (r.get("10") or {}).get("ret_pct"),
                    "10d vs benchmark": (r.get("10") or {}).get("excess_pct"),
                    "outcome": e.get("outcome"),
                    "to date %": e.get("ret_to_date_pct"),
                }
            )
        st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)
    else:
        st.caption("No recommendations to measure yet. The track record fills in as trading days pass after each run.")
    st.caption((tr or {}).get("disclaimer", ""))
