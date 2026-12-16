import time

import pandas as pd
import streamlit as st
from api import call, data_status, guard, refresh_sidebar
from auth import require_login

st.set_page_config(page_title="Data", page_icon="🗂️", layout="wide")
require_login()
st.title("Data")
st.write(
    "Real Dhaka Stock Exchange daily prices: the historical file **dse_data.csv** (2000 → Feb 2025) plus every trading "
    "day since, fetched from the DSE website's day-end archive (www.dse.com.bd). Weekly and Monthly bars are derived from Daily."
)
refresh_sidebar()

s = data_status()
if s is None:
    st.error("The backend is not reachable.")
    st.stop()

# ------------------------------------------------------------------ freshness
st.subheader("How current is the data?")
m1, m2, m3, m4 = st.columns(4)
m1.metric("Latest trading day stored", s["last_date"] or "none")
m2.metric(
    "Days behind today",
    "—" if s["days_behind"] is None else s["days_behind"],
    help=f"Today (Asia/Dhaka): {s['today']}. " "DSE is closed Friday/Saturday and on public holidays, so 1-3 days behind is normal.",
)
m3.metric("Active codes", f"{s['active_symbols']} / {s['total_symbols']}", help="Active = traded in the last 120 days.")
m4.metric(
    "Corporate-action adjustments", s["adjustments"], help="Bonus/rights issues detected by the updater; earlier prices were back-adjusted."
)
st.caption("Rows by source: " + ", ".join(f"{k}: {v:,}" for k, v in s["rows_by_source"].items()) + f" · history from {s['first_date']}")

up = s["updater"]
c1, c2 = st.columns([1, 2])
with c1:
    end = st.date_input(
        "Fetch up to",
        value=pd.Timestamp(s["today"]).date(),
        max_value=pd.Timestamp(s["today"]).date(),
        help="Default and maximum: today. The updater starts a few days before the last stored date.",
    )
    if st.button("🔄 Update from DSE now", type="primary", disabled=up["running"], use_container_width=True):
        out = guard(call, "POST", "/api/v1/data/update", json={"end_date": end.isoformat()})
        if out:
            st.toast(out["message"])
            time.sleep(1)
            st.rerun()
with c2:
    if up["running"]:
        st.info(f"Update running: {up['message']}")
        if st.button("Check progress"):
            st.rerun()
    elif up.get("last_result"):
        r = up["last_result"]
        if r.get("status") == "ok":
            st.success(
                f"Last update: {r.get('rows_written', 0):,} rows, now up to {r.get('last_date')}"
                + (f", {len(r.get('adjustments', []))} price adjustment(s)" if r.get("adjustments") else "")
            )
            if r.get("adjustments"):
                st.dataframe(pd.DataFrame(r["adjustments"]), hide_index=True)
        else:
            st.error(f"Last update failed: {r.get('message')}")
    if s.get("last_run"):
        lr = s["last_run"]
        st.caption(f"Last ingest run #{lr['id']} ({lr['kind']}, {lr['status']}): {lr['message']} · finished {lr['finished_at'] or '…'} UTC")
st.caption(
    "The backend also updates automatically every day after the market closes (default 15:30 Dhaka time) and at start-up when "
    "data is behind. Without the app running, use `python scripts/update_dse_data.py` or the Windows scheduled task."
)


def show_import_result(out: dict) -> None:
    msg = f"{out['rows_written']:,} rows written, {out['rows_rejected']:,} rejected, {out['symbols']} codes"
    if out.get("date_from"):
        msg += f" ({out['date_from']} → {out['date_to']}, {out.get('seconds', 0)} s)"
    st.success(msg + ".")
    st.cache_data.clear()


# ------------------------------------------------------------------ imports
st.divider()
c1, c2 = st.columns(2)
with c1:
    st.subheader("Re-import dse_data.csv")
    st.caption(
        "Reloads the historical file mounted on the server (DSE_CSV_PATH). Idempotent: existing days are overwritten "
        "with the same values; newer days from the updater are kept."
    )
    if st.button("Re-import historical file"):
        with st.spinner("Importing 1.38 million rows (about a minute)…"):
            out = guard(call, "POST", "/api/v1/data/import-dse-file", timeout=900)
        if out:
            st.success(
                f"{out['rows_written']:,} rows for {out['symbols']} codes ({out['date_from']} → {out['date_to']}). "
                f"Dropped: {out['dropped_non_positive']} non-positive, {out['dropped_zero_volume']} zero-volume; "
                f"repaired {out['repaired_high_low']} high/low."
            )
with c2:
    st.subheader("Upload a CSV")
    st.caption(
        "DSE layout (Date,Scrip,Open,High,Low,Close,Volume) or symbol,date,open,high,low,close,volume[,name,sector]. "
        "Existing days are updated in place, never duplicated; other data is kept. "
        "**On a small server (1 GB RAM or less) compress dse_data.csv first** (`.zip` or `.csv.gz`, "
        "about 20 MB instead of 90 MB), or use the link import below."
    )
    f = st.file_uploader("Daily price CSV (.csv, .zip or .csv.gz)", type=["csv", "zip", "gz"])
    if f and st.button("Import"):
        big = f.size > 5_000_000
        with st.spinner(f"Uploading and importing {f.size / 1e6:,.1f} MB" + (" (a large file takes 1-3 minutes)…" if big else "…")):
            out = guard(call, "POST", "/api/v1/data/import", files={"file": (f.name, f, "application/octet-stream")}, timeout=1800)
        if out:
            show_import_result(out)

    st.subheader("Import from a link")
    st.caption(
        "The server downloads the file itself, so nothing large goes through the browser. Use an https:// link to "
        "dse_data.csv, .csv.gz or .zip, e.g. a GitHub release asset or a Google Drive direct-download link."
    )
    url = st.text_input("File URL", placeholder="https://github.com/<you>/<repo>/releases/download/v1/dse_data.csv.gz")
    if url and st.button("Download and import"):
        with st.spinner("Downloading and importing (1-3 minutes for the full file)…"):
            out = guard(call, "POST", "/api/v1/data/import-url", json={"url": url.strip()}, timeout=1800)
        if out:
            show_import_result(out)

st.subheader("Codes in the database")
t = guard(call, "GET", "/api/v1/tickers", params={"tradable_only": False, "include_inactive": True})
TICKER_COLS = ["symbol", "sector", "category", "asset_type", "daily_bars", "last_date", "is_active"]
if t is not None and not t.get("tickers"):
    st.info(
        "No codes in the database yet. On a fresh install the backend downloads DSE prices from www.dse.com.bd "
        "a few seconds after start-up (watch the status above, or click **Refresh DSE data** in the sidebar); "
        "you can also import dse_data.csv above."
    )
elif t:
    # reindex: a missing column (older backend, partial row) shows as blank instead of crashing the page
    df = pd.DataFrame(t["tickers"]).reindex(columns=TICKER_COLS)
    show_all = st.checkbox("Include indices, bonds and inactive codes", value=False)
    if not show_all:
        try:
            active = pd.to_numeric(df["is_active"], errors="coerce").fillna(1) == 1
            df = df[active & ~df["asset_type"].isin(["INDEX", "GOVDBT", "CB", "DB"])]
        except (KeyError, TypeError, ValueError) as exc:
            st.warning(f"Could not filter the codes ({exc!r}); showing all of them instead.")
    try:
        st.dataframe(df, hide_index=True, use_container_width=True)
    except Exception as exc:  # never let the table take the whole page down
        st.error(f"Could not show the codes table: {exc}")

st.subheader("Recent audit events")
ev = guard(call, "GET", "/api/v1/audit", params={"limit": 30})
if ev:
    st.dataframe(ev["events"], hide_index=True, use_container_width=True)
