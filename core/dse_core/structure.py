"""Market Structure Engine: swing highs/lows, HH/HL/LH/LL, wick rejection and break of structure (BOS).

Look-ahead safety: a pivot at bar i needs `window` bars on each side, so it only becomes KNOWN at bar
i + window (`confirmed_idx`). Everything that consumes swings at bar t uses swings with confirmed_idx <= t."""

from __future__ import annotations

import numpy as np
import pandas as pd


def find_swings(df: pd.DataFrame, window: int = 5) -> pd.DataFrame:
    highs, lows = df["high"].to_numpy(), df["low"].to_numpy()
    dts = df["datetime"].astype(str).to_numpy()
    rows = []
    for i in range(window, len(df) - window):
        seg_l, seg_h = lows[i - window : i + window + 1], highs[i - window : i + window + 1]
        if int(np.argmin(seg_l)) == window:
            rows.append((i, i + window, dts[i], "swing_low", float(lows[i])))
        if int(np.argmax(seg_h)) == window:
            rows.append((i, i + window, dts[i], "swing_high", float(highs[i])))
    sw = pd.DataFrame(rows, columns=["idx", "confirmed_idx", "datetime", "swing_type", "price"])
    sw["classification"] = None
    for kind, up, down in (("swing_low", "HL", "LL"), ("swing_high", "HH", "LH")):
        mask = sw["swing_type"] == kind
        prev = sw.loc[mask, "price"].shift(1)
        sw.loc[mask, "classification"] = np.where(prev.isna(), None, np.where(sw.loc[mask, "price"] > prev, up, down))
    return sw


def swing_level_series(df: pd.DataFrame, swings: pd.DataFrame) -> pd.DataFrame:
    """Per bar: the latest and previous CONFIRMED swing low/high known at that bar (causal)."""
    n = len(df)
    cols = ["last_low", "prev_low", "last_high", "prev_high", "last_low_idx", "last_high_idx"]
    arr = {c: np.full(n, np.nan) for c in cols}
    by_conf: dict[int, list] = {}
    for r in swings.itertuples():
        by_conf.setdefault(int(r.confirmed_idx), []).append(r)
    cur = {c: np.nan for c in cols}
    for t in range(n):
        for r in by_conf.get(t, []):
            if r.swing_type == "swing_low":
                cur["prev_low"], cur["last_low"], cur["last_low_idx"] = cur["last_low"], r.price, r.idx
            else:
                cur["prev_high"], cur["last_high"], cur["last_high_idx"] = cur["last_high"], r.price, r.idx
        for c in cols:
            arr[c][t] = cur[c]
    return pd.DataFrame(arr, index=df.index)


def lower_wick_ratio(df: pd.DataFrame) -> pd.Series:
    rng = (df["high"] - df["low"]).replace(0, np.nan)
    return ((df[["open", "close"]].min(axis=1) - df["low"]) / rng).fillna(0.0)


def structure_state(df: pd.DataFrame, levels: pd.DataFrame, wick_ratio: float = 0.5) -> dict:
    """Snapshot at the last bar: trend from HH/HL vs LH/LL, support/resistance, fresh BOS, wick rejection."""
    last = levels.iloc[-1]
    ll, ph, lh, pl_ = last["last_low"], last["prev_low"], last["last_high"], last["prev_high"]
    hl = bool(ll > ph) if not (np.isnan(ll) or np.isnan(ph)) else None
    hh = bool(lh > pl_) if not (np.isnan(lh) or np.isnan(pl_)) else None
    if hl is True and hh is True:
        trend = "up"
    elif hl is False and hh is False:
        trend = "down"
    else:
        trend = "range"
    close = df["close"]
    bos = None
    for k in (1, 2, 3):  # fresh break within the last 3 bars
        if len(df) <= k:
            break
        t = len(df) - k
        ref_h, ref_l = levels["last_high"].iloc[t - 1], levels["last_low"].iloc[t - 1]
        if not np.isnan(ref_h) and close.iloc[t] > ref_h and close.iloc[t - 1] <= ref_h:
            bos = "bullish"
            break
        if not np.isnan(ref_l) and close.iloc[t] < ref_l and close.iloc[t - 1] >= ref_l:
            bos = "bearish"
            break
    wick = lower_wick_ratio(df)
    support_touch = (not np.isnan(ll)) and abs(float(df["low"].iloc[-1]) - ll) / ll <= 0.01
    return {
        "trend": trend,
        "higher_low": hl,
        "higher_high": hh,
        "support": None if np.isnan(ll) else float(ll),
        "resistance": None if np.isnan(lh) else float(lh),
        "bos": bos,
        "wick_rejection": bool(wick.iloc[-1] >= wick_ratio),
        "wick_at_support": bool(wick.iloc[-1] >= wick_ratio and support_touch),
    }
