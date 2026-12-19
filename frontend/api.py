"""Thin client for the backend API with friendly errors (used by every page)."""

import os
import time

import requests
import streamlit as st
from requests.adapters import HTTPAdapter

BASE = os.getenv("API_URL", "http://backend:8000").rstrip("/")
# Sent with every request when the backend requires it (API_KEY on the backend; see SECURITY.md).
HEADERS = {"X-API-Key": os.environ["API_KEY"].strip()} if os.getenv("API_KEY", "").strip() else {}


class ApiError(Exception):
    pass


@st.cache_resource
def _session() -> requests.Session:
    """One pooled HTTP session for every visitor's script run: reuses connections to the backend instead of opening a
    new TCP connection per call (urllib3's pool is thread-safe)."""
    s = requests.Session()
    adapter = HTTPAdapter(pool_connections=4, pool_maxsize=64)
    s.mount("http://", adapter)
    s.mount("https://", adapter)
    return s


BUSY_RETRY_MAX_S = 3.0  # a GET answered "busy" (503) is retried once after the backend's Retry-After, at most this long


def call(method: str, path: str, timeout: int = 120, **kwargs):
    for attempt in (1, 2):
        try:
            r = _session().request(method, BASE + path, timeout=timeout, headers=HEADERS, **kwargs)
        except requests.ConnectionError:
            raise ApiError("The backend is not reachable. Check that the services are running.")
        except requests.Timeout:
            raise ApiError("The backend took too long to respond. Try again in a moment.")
        if r.status_code == 503 and method == "GET" and attempt == 1:
            try:
                wait = float(r.headers.get("Retry-After", "1"))
            except ValueError:
                wait = 1.0
            time.sleep(min(max(wait, 0.5), BUSY_RETRY_MAX_S))
            continue
        break
    if r.status_code == 503:
        raise ApiError("The portal is very busy right now. Please try again in a few seconds.")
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


def data_status(fresh: bool = False):
    """How current the stored data is. Every page's sidebar asks, so the answer is shared by all visitors for a few
    seconds; `fresh` (the Data page, which follows an update's progress) always asks the backend."""
    if fresh:
        return _data_status()
    return _shared_data_status()


def _data_status():
    try:
        return call("GET", "/api/v1/data/status", timeout=15)
    except ApiError:
        return None


@st.cache_data(ttl=10, show_spinner=False)
def _shared_data_status():
    return _data_status()


@st.cache_data(ttl=600, max_entries=256, show_spinner=False)
def _cached_get(path: str, params: tuple, data_key: tuple, timeout: int):
    return call("GET", path, params=list(params) or None, timeout=timeout)


def market_get(path: str, params: dict | None = None, timeout: int = 120, quiet: bool = False):
    """GET a market-wide answer (overview, sectors, price board...) that is the same for every visitor: one backend
    call per parameter set and data version, shared by all sessions. Errors are shown (or, with `quiet`, skipped), not
    cached. Returns None on failure, like guard()."""
    key = _data_key(_shared_data_status())
    flat = []
    for k, v in sorted((params or {}).items()):
        if v is None:
            continue
        for item in v if isinstance(v, (list, tuple)) else [v]:
            flat.append((k, item))
    if key is None:
        fn, args = call, ("GET", path)
        kwargs = {"params": flat or None, "timeout": timeout}
    else:
        fn, args, kwargs = _cached_get, (path, tuple(flat), key, timeout), {}
    if quiet:
        try:
            return fn(*args, **kwargs)
        except ApiError:
            return None
    return guard(fn, *args, **kwargs)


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
