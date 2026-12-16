"""Risk Engine: stop-loss, targets, position size, risk score and flags."""

from __future__ import annotations

import math

import numpy as np


def build_plan(
    entry: float,
    atr: float,
    atr_pct: float,
    state: dict,
    fib: list[dict],
    fib_direction: str | None,
    capital: float,
    cfg: dict,
    flags: list[str],
    avg_value_bdt_mn: float | None,
    tf_conflict: float,
    p_stop: float | None = None,
) -> dict:
    r = cfg["risk"]
    buf = r["stop_buffer_pct"] / 100
    cands = []
    if state.get("support"):
        cands.append(state["support"] * (1 - buf))  # below the swing low
    if fib_direction == "up":
        inval = [lv["price"] for lv in fib if lv["kind"] == "retracement" and lv["ratio"] == 0.786]
        cands += [p * (1 - buf) for p in inval]  # Fibonacci invalidation
    valid = [s for s in cands if r["min_stop_atr"] * atr <= entry - s <= r["max_stop_atr"] * atr]
    plan_flags = list(flags)
    if valid:
        stop = max(valid)  # tightest structurally valid stop
    else:
        stop = entry - 2 * atr
        plan_flags.append("atr_fallback_stop")
    risk_per_share = max(entry - stop, 1e-9)

    ext = sorted(lv["price"] for lv in fib if lv["kind"] == "extension" and lv["price"] > entry) if fib_direction == "up" else []
    targets = [round(t, 2) for t in ext[:2]]
    mult = 2
    while len(targets) < 2:  # fill with R-multiples
        cand = round(entry + mult * risk_per_share, 2)
        if cand not in targets:
            targets.append(cand)
        mult += 1
    targets = sorted(targets)
    rr = (targets[0] - entry) / risk_per_share

    risk_amount = capital * r["risk_per_trade_pct"] / 100
    size = int(math.floor(risk_amount / risk_per_share))
    cap_size = int(math.floor(capital * cfg["portfolio"]["max_position_pct"] / 100 / entry))
    if size > cap_size:
        size = cap_size
        plan_flags.append("size_capped_by_position_limit")

    parts = {  # (value in 0-1, weight)
        "vol": (min(1.0, atr_pct / (2 * r["high_volatility_atr_pct"])), 0.30),
        "liq": (0.0 if avg_value_bdt_mn is None else float(np.clip(1 - avg_value_bdt_mn / r["min_avg_daily_value_bdt_mn"], 0, 1)), 0.20),
        "conflict": (tf_conflict, 0.20),
        "rr": (float(np.clip((2 - rr) / 2, 0, 1)), 0.15),
    }
    if p_stop is not None:
        parts["ai"] = (float(np.clip(p_stop, 0, 1)), 0.15)
    wsum = sum(w for _, w in parts.values())
    risk_score = round(100 * sum(v * w for v, w in parts.values()) / wsum, 1)
    return {
        "entry": round(entry, 2),
        "stop_loss": round(stop, 2),
        "targets": targets,
        "position_size": size,
        "risk_per_share": round(risk_per_share, 2),
        "risk_amount_bdt": round(risk_amount, 2),
        "risk_reward": round(rr, 2),
        "risk_score": risk_score,
        "risk_flags": sorted(set(plan_flags)),
    }
