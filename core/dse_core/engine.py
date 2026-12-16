"""Orchestrates one symbol across timeframes. Pure: takes DataFrames, returns a plain dict. No I/O."""

from __future__ import annotations

import math
from collections.abc import Callable

import numpy as np
import pandas as pd

from .config import MIN_BARS, TIMEFRAMES, get_config
from .features import build_features
from .fibonacci import anchors, fib_levels, zone_hit
from .indicators import compute_indicators
from .risk import build_plan
from .scoring import classify, risk_penalty, rule_confidence, rule_scores
from .structure import find_swings, structure_state, swing_level_series
from .trading_models import models_component, run_models

Predictor = Callable[[dict], "dict | None"]


def _sign(x) -> int:
    return 0 if x is None or (isinstance(x, float) and math.isnan(x)) else int(np.sign(x))


def tf_bias(state: dict, last: dict) -> float:
    """-1..1: average of structure trend, MACD histogram sign and EMA20-vs-EMA50 sign."""
    trend = {"up": 1, "down": -1}.get(state["trend"], 0)
    e20, e50 = last.get("ema20"), last.get("ema50")
    ema = _sign(e20 - e50) if e20 is not None and e50 is not None else 0
    return round((trend + _sign(last.get("macd_hist")) + ema) / 3, 3)


def bias_label(b: float) -> str:
    return "bullish" if b > 0.34 else ("bearish" if b < -0.34 else "neutral")


def analyze_timeframe(df: pd.DataFrame, tf: str, cfg: dict) -> dict:
    ind = compute_indicators(df, cfg)
    sw = find_swings(df, cfg["structure"]["pivot_window"])
    lv = swing_level_series(df, sw)
    state = structure_state(df, lv, cfg["structure"]["wick_rejection_ratio"])
    last = {k: (None if (isinstance(v, float) and math.isnan(v)) else v) for k, v in ind.iloc[-1].to_dict().items()}
    close = float(df["close"].iloc[-1])
    anchor = anchors(lv.iloc[-1].to_dict())
    fib = (
        fib_levels(anchor["low"], anchor["high"], anchor["direction"], cfg["fibonacci"]["retracement"], cfg["fibonacci"]["extension"])
        if anchor
        else []
    )
    zone = zone_hit(close, fib, cfg["fibonacci"]["zone_tolerance_pct"]) if fib else None
    models = run_models(tf, last, state, zone, cfg)
    return {
        "tf": tf,
        "df": df,
        "ind": ind,
        "swings": sw,
        "levels": lv,
        "state": state,
        "last": last,
        "close": close,
        "anchor": anchor,
        "fib": fib,
        "zone": zone,
        "models": models,
        "bias": tf_bias(state, last),
    }


def _score(res: dict, htf_bias: float, conflict: float, cfg: dict) -> dict:
    feats = build_features(res["df"], cfg).iloc[[-1]]
    comp = rule_scores(feats, htf_bias, models_component(res["models"]), cfg["weights"]).iloc[0].to_dict()
    total = comp.pop("total")
    last = res["last"]
    vol_ma = last.get("volume_ma")
    avg_value = None if vol_ma is None else vol_ma * res["close"] / 1e6
    penalty, flags = risk_penalty(last.get("atr_pct") or 0.0, avg_value, conflict, cfg)
    final = float(np.clip(total - penalty, 0, 100))
    action = classify(final, cfg["action_thresholds"])
    return {
        "components": {k: round(float(v), 1) for k, v in comp.items()},
        "risk_penalty": round(penalty, 1),
        "final_score": round(final, 1),
        "action": action,
        "confidence": rule_confidence(comp, final),
        "risk_flags": flags,
        "avg_value_bdt_mn": None if avg_value is None else round(avg_value, 2),
        "features": {k: (None if v != v else float(v)) for k, v in feats.iloc[0].to_dict().items()},
    }


def analyze_symbol(
    frames: dict[str, pd.DataFrame],
    cfg: dict | None = None,
    capital: float = 1_000_000.0,
    predictor: Predictor | None = None,
    context_tf: str = "D",
) -> dict:
    cfg = cfg or get_config()
    results = {tf: analyze_timeframe(df, tf, cfg) for tf, df in frames.items() if len(df) >= MIN_BARS[tf]}
    if context_tf not in results:
        raise ValueError(f"not enough {context_tf} bars (need {MIN_BARS[context_tf]})")
    order = [t for t in TIMEFRAMES if t in results]  # M, W, D, H = coarse -> fine
    biases = {t: results[t].get("bias", 0.0) for t in order}

    scored = {}
    for i, tf in enumerate(order):
        higher = [biases[t] for t in order[:i]] or [biases[tf]]
        others = [b for t, b in biases.items() if t != tf and b != 0]
        own = biases[tf]
        conflict = float(np.mean([1.0 if own * b < 0 else 0.0 for b in others])) if own != 0 and others else 0.0
        scored[tf] = _score(results[tf], float(np.mean(higher)), conflict, cfg)

    ctx, ctx_res = scored[context_tf], results[context_tf]
    alignment = {t: bias_label(biases[t]) for t in order}
    action, conf, why = ctx["action"], ctx["confidence"], []
    higher_tfs = [t for t in order if t in ("M", "W")]
    if action == "Buy" and higher_tfs and all(alignment[t] == "bearish" for t in higher_tfs):
        action = "Watchlist"
        why.append("downgraded: higher timeframes bearish")
    aligned = sum(1 for t in higher_tfs if alignment[t] == "bullish")
    conf = float(np.clip(conf + 5 * aligned - (10 if "timeframe_conflict" in ctx["risk_flags"] else 0), 0, 100))
    why += [f"{k} strong" for k, v in ctx["components"].items() if v >= 65]
    why += [f"{k} weak" for k, v in ctx["components"].items() if v <= 35]
    for m in ctx_res["models"]:
        if m.detected_setup:
            why.append(f"model:{m.model_name}:{m.bias}")

    ai = predictor(ctx["features"]) if predictor else None
    conf_rule = round(conf, 1)
    if ai and ai.get("trusted_success") and ai.get("base_rate"):  # gate: only a model that beat the baselines may adjust
        lo, hi = cfg["ai"]["edge_clip"]
        edge = float(np.clip(ai["p_success"] / ai["base_rate"], lo, hi))
        conf = float(np.clip(conf * edge, 0, 100))
        why.append(f"ai_edge:{edge:.2f}")

    last = ctx_res["last"]
    others = [b for t, b in biases.items() if t != context_tf and b != 0]
    own = biases[context_tf]
    conflict = float(np.mean([1.0 if own * b < 0 else 0.0 for b in others])) if own != 0 and others else 0.0
    plan = build_plan(
        ctx_res["close"],
        last["atr"],
        last["atr_pct"],
        ctx_res["state"],
        ctx_res["fib"],
        ctx_res["anchor"]["direction"] if ctx_res["anchor"] else None,
        capital,
        cfg,
        ctx["risk_flags"],
        ctx["avg_value_bdt_mn"],
        conflict,
        ai["p_stop"] if ai and ai.get("trusted_stop") else None,
    )
    return {
        "context_timeframe": context_tf,
        "as_of": str(ctx_res["df"]["datetime"].iloc[-1]),
        "action": action,
        "score": ctx["final_score"],
        "confidence_rule": conf_rule,
        "confidence": round(conf, 1),
        "ai": ai,
        "why": why,
        "alignment": alignment,
        "plan": plan,
        "per_timeframe": scored,
        "results": results,
        "weights_version": cfg["weights_version"],
    }
