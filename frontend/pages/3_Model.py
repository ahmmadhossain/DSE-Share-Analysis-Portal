import pandas as pd
import streamlit as st
from api import ApiError, call, guard, refresh_sidebar
from auth import require_login

st.set_page_config(page_title="Model", page_icon="🧪", layout="wide")
require_login()
refresh_sidebar()
st.title("AI model evaluation")
st.write(
    "Gradient-boosting model, walk-forward validated with a purge gap, compared with two baselines. "
    "Target: price reaches +2 ATR before −1 ATR within 10 trading days."
)

if st.button("Retrain on current data"):
    with st.spinner("Training on all active DSE shares (walk-forward evaluation + final fit, a few minutes)…"):
        guard(call, "POST", "/api/v1/model/train", timeout=1800)
    st.cache_data.clear()

try:
    info = call("GET", "/api/v1/model/info")
except ApiError as exc:
    st.info(f"No trained model yet ({exc}). Load data, then retrain.")
    st.stop()

if info["synthetic_share"] > 0:
    st.warning(
        f"{info['synthetic_share']:.0%} of the training rows are synthetic. On synthetic (edge-free) data a good pipeline "
        "should score near chance; real conclusions need real DSE data.",
        icon="⚠️",
    )
st.caption(f"Version {info['version']} · {info['n_rows']:,} rows · {info['n_symbols']} shares · {info['date_from']} → {info['date_to']}")

for name, t in info["targets"].items():
    st.subheader(f"Target: {name}")
    rows = [
        {"Method": label, **t["mean"][key]}
        for label, key in (
            ("Gradient boosting (calibrated)", "model"),
            ("Rule-based score baseline", "rule_baseline"),
            ("Constant base-rate baseline", "constant_baseline"),
        )
    ]
    st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)
    (st.success if t["passes_gate"] else st.info)(
        "Passes the gate: allowed to adjust signal confidence."
        if t["passes_gate"]
        else "Does not pass the gate (needs AUC ≥ 0.55 and a better Brier score than the constant baseline), so it is informational only."
    )
    with st.expander("Per-fold results and failure cases"):
        st.dataframe(pd.json_normalize(t["folds"]), hide_index=True, use_container_width=True)
        st.write("Most confident wrong predictions:")
        st.dataframe(pd.DataFrame(t["failure_cases"]), hide_index=True, use_container_width=True)
