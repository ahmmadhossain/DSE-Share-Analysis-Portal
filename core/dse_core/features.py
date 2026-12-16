"""Causal per-bar feature frame used by the rule baseline and the ML model.
Feature at bar t depends only on bars <= t (verified by tests/test_causality.py)."""

from __future__ import annotations

import numpy as np
import pandas as pd

from .config import get_config
from .indicators import compute_indicators
from .structure import find_swings, lower_wick_ratio, swing_level_series

FEATURE_COLUMNS = [
    "rsi",
    "rsi_slope",
    "macd_hist_n",
    "macd_hist_slope_n",
    "mfi",
    "rel_volume",
    "atr_pct",
    "ret_1",
    "ret_5",
    "ret_20",
    "ema_ratio",
    "close_to_ema50",
    "dist_low_atr",
    "dist_high_atr",
    "fib_pos",
    "higher_low",
    "wick_ratio",
]


def build_features(df: pd.DataFrame, cfg: dict | None = None) -> pd.DataFrame:
    cfg = cfg or get_config()
    ind = compute_indicators(df, cfg)
    sw = find_swings(df, cfg["structure"]["pivot_window"])
    lv = swing_level_series(df, sw)
    c = df["close"]
    f = pd.DataFrame(index=df.index)
    f["rsi"] = ind["rsi"]
    f["rsi_slope"] = ind["rsi_slope"]
    f["macd_hist_n"] = ind["macd_hist"] / c * 100
    f["macd_hist_slope_n"] = ind["macd_hist_slope"] / c * 100
    f["mfi"] = ind["mfi"]
    f["rel_volume"] = ind["rel_volume"]
    f["atr_pct"] = ind["atr_pct"]
    f["ret_1"] = c.pct_change(1)
    f["ret_5"] = c.pct_change(5)
    f["ret_20"] = c.pct_change(20)
    f["ema_ratio"] = ind["ema20"] / ind["ema50"] - 1
    f["close_to_ema50"] = c / ind["ema50"] - 1
    f["dist_low_atr"] = (c - lv["last_low"]) / ind["atr"]
    f["dist_high_atr"] = (lv["last_high"] - c) / ind["atr"]
    rng = (lv["last_high"] - lv["last_low"]).where(lambda s: s > 0)
    f["fib_pos"] = ((c - lv["last_low"]) / rng).clip(-1, 2)
    f["higher_low"] = (lv["last_low"] > lv["prev_low"]).astype(float).where(lv["prev_low"].notna())
    f["wick_ratio"] = lower_wick_ratio(df)
    return f[FEATURE_COLUMNS].replace([np.inf, -np.inf], np.nan)
