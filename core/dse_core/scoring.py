"""Modern Model Engine: weighted composite score minus a risk penalty, then action classification.
Component functions are vectorised (numpy), so one implementation serves both the live engine and the
rule-score baseline used to judge the ML model."""

from __future__ import annotations

import numpy as np
import pandas as pd


def _clip(x, lo=0.0, hi=100.0):
    return np.clip(x, lo, hi)


def momentum_score(rsi, macd_hist_n, macd_hist_slope_n):
    rsi_part = _clip(50 + (rsi - 50) * 1.2 - np.where(rsi > 75, (rsi - 75) * 3, 0))
    macd_part = _clip(50 + 25 * np.tanh(macd_hist_n / 0.5) + 25 * np.tanh(macd_hist_slope_n / 0.2))
    return 0.5 * rsi_part + 0.5 * macd_part


def flow_score(mfi):
    return _clip(50 + (mfi - 50) - np.where(mfi > 85, (mfi - 85) * 3, 0))


def volume_score(rel_volume, ret_1):
    return _clip(50 + np.sign(ret_1) * np.clip(25 * (rel_volume - 1), -25, 25))


def trend_score(ema_ratio, close_to_ema50, htf_bias=0.0):
    local = 0.5 * np.tanh(ema_ratio / 0.03) + 0.5 * np.tanh(close_to_ema50 / 0.05)
    return _clip(50 + 50 * (0.5 * local + 0.5 * htf_bias))


def fib_score(fib_pos, higher_low):
    hl = np.nan_to_num(higher_low, nan=0.0) > 0.5
    return np.select(
        [fib_pos < 0, (fib_pos >= 0.382) & (fib_pos <= 0.618) & hl, (fib_pos > 0.618) & (fib_pos <= 0.786), fib_pos > 1.0, fib_pos > 0.786],
        [20.0, 80.0, 60.0, 65.0, 55.0],
        default=50.0,
    )


def rule_scores(f: pd.DataFrame, htf_bias=0.0, models_component=50.0, weights: dict | None = None) -> pd.DataFrame:
    """f: feature frame (see features.FEATURE_COLUMNS). Returns component scores + weighted total (no penalty)."""
    from .config import DEFAULTS

    w = weights or DEFAULTS["weights"]
    out = pd.DataFrame(index=f.index)
    out["trend"] = trend_score(f["ema_ratio"], f["close_to_ema50"], htf_bias)
    out["momentum"] = momentum_score(f["rsi"], f["macd_hist_n"], f["macd_hist_slope_n"])
    out["flow"] = flow_score(f["mfi"])
    out["volume"] = volume_score(f["rel_volume"], f["ret_1"])
    out["fib_confluence"] = fib_score(f["fib_pos"].to_numpy(), f["higher_low"].to_numpy())
    out["trading_models"] = models_component
    out = out.fillna(50.0)  # a component with missing inputs (e.g. EMA50 on a short Monthly history) is neutral
    out["total"] = sum(out[k] * w[k] for k in w)
    return out


def risk_penalty(atr_pct: float, avg_value_bdt_mn: float | None, tf_conflict: float, cfg: dict) -> tuple[float, list[str]]:
    r = cfg["risk"]
    vol = float(np.clip((atr_pct - 3.0) / 5.0, 0, 1))
    liq = 0.0
    if avg_value_bdt_mn is not None:
        liq = float(np.clip(1 - avg_value_bdt_mn / r["min_avg_daily_value_bdt_mn"], 0, 1))
    flags = []
    if atr_pct >= r["high_volatility_atr_pct"]:
        flags.append("high_volatility")
    if avg_value_bdt_mn is not None and avg_value_bdt_mn < r["min_avg_daily_value_bdt_mn"]:
        flags.append("low_liquidity")
    if tf_conflict >= 0.5:
        flags.append("timeframe_conflict")
    return cfg["risk_penalty_max"] * (0.4 * vol + 0.3 * liq + 0.3 * tf_conflict), flags


def classify(final_score: float, th: dict) -> str:
    if final_score >= th["buy"]:
        return "Buy"
    if final_score >= th["watchlist"]:
        return "Watchlist"
    if final_score < th["sell"]:
        return "Sell"
    return "Hold"


def rule_confidence(components: dict, final_score: float) -> float:
    """Agreement of components with the score's side of 50, blended with the score's distance from neutral."""
    side = np.sign(final_score - 50) or 1.0
    vals = [v for k, v in components.items() if k != "total"]
    agree = float(np.mean([np.sign(v - 50) == side for v in vals]))
    strength = min(1.0, abs(final_score - 50) / 30)
    return round(100 * (0.5 * agree + 0.5 * strength), 1)
