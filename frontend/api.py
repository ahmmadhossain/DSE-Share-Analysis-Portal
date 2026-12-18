"""Thin client for the backend API with friendly errors (used by every page)."""

import os

import requests
import streamlit as st

BASE = os.getenv("API_URL", "http://backend:8000").rstrip("/")
# Sent with every request when the backend requires it (API_KEY on the backend; see SECURITY.md).
HEADERS = {"X-API-Key": os.environ["API_KEY"].strip()} if os.getenv("API_KEY", "").strip() else {}


class ApiError(Exception):
    pass


def call(method: str, path: str, timeout: int = 120, **kwargs):
    try:
        r = requests.request(method, BASE + path, timeout=timeout, headers=HEADERS, **kwargs)
    except requests.ConnectionError:
        raise ApiError("The backend is not reachable. Check that the services are running.")
    except requests.Timeout:
        raise ApiError("The backend took too long to respond. Try again in a moment.")
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail", r.text)
        except ValueError:
            detail = r.text
        raise ApiError(f"{r.status_code}: {detail}")
    if r.status_code == 204 or not r.content:  # e.g. DELETE
        return {}
    return r.json()


def guard(fn, *args, **kwargs):
    """Run an API call; show a readable error instead of a stack trace. Returns None on failure."""
    try:
        return fn(*args, **kwargs)
    except ApiError as exc:
        st.error(str(exc))
        return None


def data_status():
    try:
        return call("GET", "/api/v1/data/status", timeout=15)
    except ApiError:
        return None


def refresh_sidebar():
    """Sidebar block on every page: how current the DSE data is, plus a one-click refresh."""
    s = data_status()
    with st.sidebar:
        st.markdown("**DSE data**")
        if not s or not s.get("last_date"):
            st.caption("No data loaded yet.")
            return s
        lag = s["days_behind"]
        st.caption(f"Up to **{s['last_date']}** · {s['active_symbols']} active codes")
        if s["updater"]["running"]:
            st.info(f"Updating… {s['updater']['message']}")
        elif lag is not None and lag > 3:
            st.warning(f"{lag} days behind today ({s['today']}).")
        if st.button(
            "🔄 Refresh DSE data",
            use_container_width=True,
            disabled=s["updater"]["running"],
            help="Fetch every DSE trading day since the last stored date, up to today, from www.dse.com.bd",
        ):
            out = guard(call, "POST", "/api/v1/data/update", json={})
            if out:
                st.toast("Update started. It runs in the background; this panel shows its progress.")
                st.cache_data.clear()
        res = s["updater"].get("last_result")
        if res and res.get("status") == "failed":
            st.error(f"Last update failed: {res.get('message')}")
    return s


@st.cache_data(ttl=600, max_entries=16, show_spinner=False)
def _tickers(params: tuple, data_key: tuple):
    """The ticker list barely changes between clicks: keep it per parameter set until the stored data changes
    (`data_key` comes from /data/status, which the sidebar fetches anyway). Errors are not cached."""
    return call("GET", "/api/v1/tickers", params=dict(params) or None)


def _data_key(s) -> tuple | None:
    if not s:
        return None
    run = s.get("last_run") or {}
    return (s.get("last_date"), s.get("active_symbols"), s.get("total_symbols"), s.get("adjustments"), run.get("id"), run.get("status"))


def tickers_with_banner(**params):
    s = refresh_sidebar()
    key = _data_key(s)
    if key is None or s["updater"]["running"]:  # no status, or prices are being written: always ask the backend
        data = guard(call, "GET", "/api/v1/tickers", params=params or None)
    else:
        data = guard(_tickers, tuple(sorted(params.items())), key)
    if data and data["synthetic_rows"]:
        st.warning(
            f"{data['synthetic_rows']:,} price rows are synthetic, not DSE prices. Re-import dse_data.csv on the Data page.", icon="⚠️"
        )
    return data
