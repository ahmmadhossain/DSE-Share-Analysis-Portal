"""Trading Models: three transparent setups on one timeframe. Each returns the standard ModelOutput.
DSE note: retail short selling is not practical, so a 'bearish' bias means avoid/exit, not short."""

from __future__ import annotations

import math

from .contracts import ModelOutput


def _ok(*xs) -> bool:
    return all(x is not None and not (isinstance(x, float) and math.isnan(x)) for x in xs)


def fib_pullback_uptrend(tf: str, last: dict, state: dict, zone: dict | None) -> ModelOutput:
    tags, conf = [], 0.0
    setup = state["trend"] == "up" and zone is not None and zone["ratio"] in (0.382, 0.5, 0.618)
    if setup:
        conf = 50.0
        tags.append(f"fib_{zone['ratio']}")
        if _ok(last["rsi"]) and 40 <= last["rsi"] <= 60 and last["rsi_slope"] > 0:
            conf += 15
            tags.append("rsi_turning_up")
        if last["flow_state"] == "inflow":
            conf += 10
            tags.append("money_inflow")
        if state["wick_rejection"]:
            conf += 10
            tags.append("wick_rejection")
    levels = {"support": state["support"], "zone_price": zone["price"] if zone else None}
    return ModelOutput("fib_pullback_uptrend", tf, bool(setup), "bullish" if setup else "neutral", min(conf, 95.0), levels, tags)


def higher_low_reversal(tf: str, last: dict, state: dict) -> ModelOutput:
    setup = bool(state["wick_at_support"] and _ok(last["rsi"]) and last["rsi"] < 45 and last["rsi_slope"] > 0)
    tags, conf = [], 0.0
    if setup:
        conf = 45.0
        tags += ["wick_at_support", "rsi_recovering"]
        if state["higher_low"]:
            conf += 20
            tags.append("higher_low")
        if last["vol_divergence"] == "bullish":
            conf += 15
            tags.append("selling_exhaustion")
    return ModelOutput(
        "higher_low_reversal", tf, setup, "bullish" if setup else "neutral", min(conf, 95.0), {"support": state["support"]}, tags
    )


def breakout_bos(tf: str, last: dict, state: dict, rel_volume_min: float) -> ModelOutput:
    bull = state["bos"] == "bullish"
    bear = state["bos"] == "bearish"
    tags, conf = [], 0.0
    if bull:
        conf = 45.0
        tags.append("bos_bullish")
        if _ok(last["rel_volume"]) and last["rel_volume"] >= rel_volume_min:
            conf += 20
            tags.append("volume_confirms")
        if _ok(last["macd_hist"]) and last["macd_hist"] > 0:
            conf += 15
            tags.append("macd_positive")
    elif bear:
        conf = 50.0
        tags.append("bos_bearish")
        if _ok(last["rel_volume"]) and last["rel_volume"] >= rel_volume_min:
            conf += 15
            tags.append("volume_confirms")
    bias = "bullish" if bull else ("bearish" if bear else "neutral")
    return ModelOutput(
        "breakout_bos", tf, bull or bear, bias, min(conf, 95.0), {"resistance": state["resistance"], "support": state["support"]}, tags
    )


def run_models(tf: str, last: dict, state: dict, zone: dict | None, cfg: dict) -> list[ModelOutput]:
    return [
        fib_pullback_uptrend(tf, last, state, zone),
        higher_low_reversal(tf, last, state),
        breakout_bos(tf, last, state, cfg["volume"]["confirm_rel_volume"]),
    ]


def models_component(outputs: list[ModelOutput]) -> float:
    """0-100: 50 neutral; strongest bullish setup pushes up, strongest bearish pushes down."""
    bull = max([o.confidence for o in outputs if o.detected_setup and o.bias == "bullish"], default=0.0)
    bear = max([o.confidence for o in outputs if o.detected_setup and o.bias == "bearish"], default=0.0)
    return float(max(0.0, min(100.0, 50 + 0.5 * (bull - bear))))
