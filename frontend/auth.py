"""Optional password for the web UI (UI_PASSWORD). Every page calls require_login() right after set_page_config.

Empty UI_PASSWORD (default): no login, as before, which is fine on your own PC. On a server reachable from the internet,
set it so strangers cannot import files, retrain the model or edit your watchlist and trades. A browser session stays
signed in until the tab is closed or reloaded. Use HTTPS in front of the portal so the password is not sent in clear text.
"""

import hmac
import os
import time

import streamlit as st
from brand import NAME

UI_PASSWORD = os.getenv("UI_PASSWORD", "")
_KEY = "_dse_portal_signed_in"


def password_ok(given: str, expected: str) -> bool:
    return bool(expected) and hmac.compare_digest(given.encode(), expected.encode())


def require_login() -> None:
    """Show a sign-in form and stop the page until the right password is entered (no-op without UI_PASSWORD)."""
    if not UI_PASSWORD or st.session_state.get(_KEY):
        return
    st.title(NAME)
    with st.form("sign-in"):
        given = st.text_input("Password", type="password")
        submitted = st.form_submit_button("Sign in")
    if submitted:
        if password_ok(given, UI_PASSWORD):
            st.session_state[_KEY] = True
            st.rerun()
        time.sleep(1)  # slows down password guessing
        st.error("Wrong password.")
    st.stop()
