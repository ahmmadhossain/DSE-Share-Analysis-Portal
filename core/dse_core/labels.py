"""Triple-barrier-style labels for daily bars.
success  = price reaches close + target_atr*ATR BEFORE it reaches close - stop_atr*ATR within `horizon` bars.
stop_hit = the stop barrier is touched first (or in the same bar as the target: conservative) within `horizon` bars.
Bars without a full forward window get NaN (never guessed)."""

from __future__ import annotations

import numpy as np
import pandas as pd

from .indicators import atr


def make_labels(df: pd.DataFrame, horizon: int = 10, target_atr: float = 2.0, stop_atr: float = 1.0, atr_period: int = 14) -> pd.DataFrame:
    a = atr(df["high"], df["low"], df["close"], atr_period).to_numpy()
    c, h, l = df["close"].to_numpy(), df["high"].to_numpy(), df["low"].to_numpy()
    n = len(df)
    success = np.full(n, np.nan)
    stop = np.full(n, np.nan)
    for t in range(n - horizon):
        if np.isnan(a[t]):
            continue
        up, dn = c[t] + target_atr * a[t], c[t] - stop_atr * a[t]
        s = p = 0.0
        for j in range(t + 1, t + horizon + 1):
            hit_dn, hit_up = l[j] <= dn, h[j] >= up
            if hit_dn:  # same-bar ambiguity resolves to the stop
                p = 1.0
                break
            if hit_up:
                s = 1.0
                break
        success[t], stop[t] = s, p
    return pd.DataFrame({"success": success, "stop_hit": stop}, index=df.index)
