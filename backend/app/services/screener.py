"""Custom share screener over the market snapshot, plus saved filter sets.

Filters are a plain dict (validated by the API's ScreenFilters model); every key is optional and filters combine with
AND. A few ready-made presets are offered next to the user's own saved screens."""

from __future__ import annotations

import json
import sqlite3

import pandas as pd

from dse_core.db import repository as repo

from . import market

# filter key -> (snapshot column, comparison)
RANGE_FILTERS = {
    "price_min": ("close", ">="),
    "price_max": ("close", "<="),
    "change_pct_min": ("change_pct", ">="),
    "change_pct_max": ("change_pct", "<="),
    "rsi_min": ("rsi14", ">="),
    "rsi_max": ("rsi14", "<="),
    "min_rel_volume": ("rel_volume", ">="),
    "min_turnover_bdt": ("turnover_bdt", ">="),
    "ret_7d_min": ("ret_7d", ">="),
    "ret_7d_max": ("ret_7d", "<="),
    "ret_30d_min": ("ret_30d", ">="),
    "ret_30d_max": ("ret_30d", "<="),
    "ret_365d_min": ("ret_365d", ">="),
    "ret_365d_max": ("ret_365d", "<="),
    "signal_score_min": ("signal_score", ">="),
}
LIST_FILTERS = {"sectors": "sector", "categories": "category", "signals": "signal"}
SORTABLE = set(market.ROW_COLUMNS) - {"name", "sector", "category", "last_date", "signal", "high", "low"}

PRESETS: dict[str, dict] = {
    "Oversold (RSI below 30)": {"rsi_max": 30},
    "Overbought (RSI above 70)": {"rsi_min": 70},
    "Volume spike (2x the 20-day average)": {"min_rel_volume": 2, "traded_today": True},
    "Near 52-week high (within 3%)": {"within_pct_of_52w_high": 3},
    "Near 52-week low (within 3%)": {"within_pct_of_52w_low": 3},
    "Buy signals, category A": {"signals": ["Buy"], "categories": ["A"]},
}


def apply(as_of: str, snap: pd.DataFrame, filters: dict) -> pd.DataFrame:
    """Rows of `snap` that pass every filter. A row with a missing value fails any filter on that value."""
    mask = pd.Series(True, index=snap.index)
    for key, (col, op) in RANGE_FILTERS.items():
        v = filters.get(key)
        if v is not None:
            mask &= snap[col] >= v if op == ">=" else snap[col] <= v
    for key, col in LIST_FILTERS.items():
        values = filters.get(key)
        if values:
            mask &= snap[col].isin(values)
    if filters.get("within_pct_of_52w_high") is not None:
        mask &= snap["pct_from_52w_high"] >= -float(filters["within_pct_of_52w_high"])
    if filters.get("within_pct_of_52w_low") is not None:
        mask &= snap["pct_from_52w_low"] <= float(filters["within_pct_of_52w_low"])
    if filters.get("traded_today"):
        mask &= snap["last_date"] == as_of[:10]
    if filters.get("symbols"):
        mask &= snap["symbol"].isin(filters["symbols"])
    return snap[mask.fillna(False)]


def run(conn: sqlite3.Connection, filters: dict, sort_by: str = "turnover_bdt", descending: bool = True, limit: int = 200) -> dict:
    if sort_by not in SORTABLE:
        raise ValueError(f"sort_by must be one of {sorted(SORTABLE)}")
    as_of, snap = market.snapshot(conn)
    hits = apply(as_of, snap, filters).sort_values(sort_by, ascending=not descending, na_position="last")
    notes = []
    if filters.get("signals") and snap["signal"].isna().all():
        notes.append("No signals stored yet: run the signal scanner once so the signal filter has data.")
    return {"as_of": as_of, "universe": int(len(snap)), "matches": int(len(hits)), "rows": market.records(hits.head(limit)), "notes": notes}


# --------------------------------------------------------------------------------------------- saved screens
def list_screens(conn: sqlite3.Connection) -> dict:
    rows = conn.execute("SELECT name, filters_json, created_at, updated_at FROM saved_screens ORDER BY name").fetchall()
    return {
        "saved": [
            {"name": r["name"], "filters": json.loads(r["filters_json"]), "created_at": r["created_at"], "updated_at": r["updated_at"]}
            for r in rows
        ],
        "presets": [{"name": k, "filters": v} for k, v in PRESETS.items()],
    }


def save_screen(conn: sqlite3.Connection, name: str, filters: dict) -> dict:
    conn.execute(
        """INSERT INTO saved_screens (name, filters_json) VALUES (?, ?)
           ON CONFLICT(name) DO UPDATE SET filters_json=excluded.filters_json, updated_at=datetime('now')""",
        (name, json.dumps(filters, sort_keys=True)),
    )
    repo.log_audit(conn, "screen_saved", name, filters, actor="user", commit=False)
    conn.commit()
    return {"name": name, "filters": filters}


def get_screen(conn: sqlite3.Connection, name: str) -> dict | None:
    row = conn.execute("SELECT filters_json FROM saved_screens WHERE name=?", (name,)).fetchone()
    if row:
        return json.loads(row[0])
    return PRESETS.get(name)


def delete_screen(conn: sqlite3.Connection, name: str) -> bool:
    n = conn.execute("DELETE FROM saved_screens WHERE name=?", (name,)).rowcount
    if n:
        repo.log_audit(conn, "screen_deleted", name, actor="user", commit=False)
    conn.commit()
    return bool(n)
