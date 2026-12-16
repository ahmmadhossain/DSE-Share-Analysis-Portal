"""Sector performance for the last session and over longer periods, from the shared market snapshot.

Sector "change" is the equal-weighted average (also median and turnover-weighted) of the shares' daily change: the
portal has no free-float market capitalisation, so it does not rebuild DSE's official sector indices."""

from __future__ import annotations

import sqlite3

from . import market


def performance(conn: sqlite3.Connection) -> dict:
    as_of, snap = market.snapshot(conn)
    snap = snap.assign(sector=snap["sector"].fillna("Unknown"), traded=snap["last_date"] == as_of[:10])
    total_turnover = snap.loc[snap["traded"], "turnover_bdt"].sum()
    rows = []
    for sector, s in snap.groupby("sector"):
        t = s[s["traded"]].dropna(subset=["change_pct"])
        turnover = s.loc[s["traded"], "turnover_bdt"].sum()
        w = t["turnover_bdt"]
        best = t.sort_values("change_pct", ascending=False).head(1)
        worst = t.sort_values("change_pct").head(1)
        rows.append(
            {
                "sector": sector,
                "symbols": int(len(s)),
                "traded": int(s["traded"].sum()),
                "advancers": int((t["change_pct"] > market.UNCHANGED_TOLERANCE_PCT).sum()),
                "decliners": int((t["change_pct"] < -market.UNCHANGED_TOLERANCE_PCT).sum()),
                "avg_change_pct": market.clean(t["change_pct"].mean()) if len(t) else None,
                "median_change_pct": market.median(t["change_pct"]),
                "turnover_weighted_change_pct": market.clean((t["change_pct"] * w).sum() / w.sum()) if w.sum() > 0 else None,
                "turnover_bdt": market.clean(turnover),
                "turnover_share_pct": market.clean(turnover / total_turnover * 100) if total_turnover else None,
                **{f"median_ret_{p}": market.median(s[f"ret_{p}"]) for p in market.RETURN_PERIODS},
                "top_gainer": best["symbol"].iloc[0] if len(best) else None,
                "top_loser": worst["symbol"].iloc[0] if len(worst) else None,
            }
        )
    rows.sort(key=lambda r: (r["turnover_bdt"] or 0), reverse=True)
    return {"as_of": as_of, "sectors": rows}
