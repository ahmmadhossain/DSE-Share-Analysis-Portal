"""Indicator Engine: RSI (Wilder), MACD, Money Flow Index, volume analytics, ATR, EMAs, SMAs and Bollinger Bands.
All calculations are causal: the value at bar t uses only bars <= t."""

from __future__ import annotations

import numpy as np
import pandas as pd


def ema(close: pd.Series, period: int) -> pd.Series:
    """Exponential moving average; empty until `period` bars exist."""
    return close.ewm(span=period, adjust=False, min_periods=period).mean()


def sma(close: pd.Series, period: int) -> pd.Series:
    """Simple moving average of the last `period` closes."""
    return close.rolling(period).mean()


def bollinger(close: pd.Series, period: int = 20, num_std: float = 2.0) -> pd.DataFrame:
    """Bollinger Bands: SMA(period) +/- num_std population standard deviations of the same window."""
    mid = sma(close, period)
    sd = close.rolling(period).std(ddof=0)
    return pd.DataFrame({"bb_middle": mid, "bb_upper": mid + num_std * sd, "bb_lower": mid - num_std * sd})


def rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    avg_gain = gain.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss
    out = 100 - 100 / (1 + rs)
    out = out.where(avg_loss != 0, 100.0)
    out = out.where(~((avg_gain == 0) & (avg_loss == 0)), 50.0)
    return out.where(avg_gain.notna())


def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.DataFrame:
    line = close.ewm(span=fast, adjust=False, min_periods=slow).mean() - close.ewm(span=slow, adjust=False, min_periods=slow).mean()
    sig = line.ewm(span=signal, adjust=False, min_periods=signal).mean()
    return pd.DataFrame({"macd": line, "macd_signal": sig, "macd_hist": line - sig})


def mfi(high: pd.Series, low: pd.Series, close: pd.Series, volume: pd.Series, period: int = 14) -> pd.Series:
    tp = (high + low + close) / 3
    raw = tp * volume
    up = tp.diff() > 0
    down = tp.diff() < 0
    pos = raw.where(up, 0.0).rolling(period).sum()
    neg = raw.where(down, 0.0).rolling(period).sum()
    ratio = pos / neg
    out = 100 - 100 / (1 + ratio)
    out = out.where(neg != 0, 100.0)
    out = out.where(~((pos == 0) & (neg == 0)), 50.0)
    return out.where(tp.rolling(period + 1).count() == period + 1)


def atr(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.Series:
    prev = close.shift(1)
    tr = pd.concat([high - low, (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()


def compute_indicators(df: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Return a frame aligned to df with every indicator and derived flag."""
    c, h, l, v = df["close"], df["high"], df["low"], df["volume"]
    out = pd.DataFrame(index=df.index)
    out["rsi"] = rsi(c, cfg["rsi"]["period"])
    out["rsi_slope"] = out["rsi"].diff(3)
    out["rsi_zone"] = np.select(
        [out["rsi"] < cfg["rsi"]["oversold"], out["rsi"] > cfg["rsi"]["overbought"]], ["oversold", "overbought"], "neutral"
    )
    out.loc[out["rsi"].isna(), "rsi_zone"] = None

    m = macd(c, **cfg["macd"])
    out = out.join(m)
    prev_diff = (m["macd"] - m["macd_signal"]).shift(1)
    diff = m["macd"] - m["macd_signal"]
    out["macd_cross"] = np.select([(diff > 0) & (prev_diff <= 0), (diff < 0) & (prev_diff >= 0)], ["bullish", "bearish"], None)
    out["macd_regime"] = np.where(m["macd"].isna(), None, np.where(m["macd"] >= 0, "above", "below"))
    out["macd_hist_slope"] = m["macd_hist"].diff(1)

    out["mfi"] = mfi(h, l, c, v, cfg["mfi"]["period"])
    out["flow_state"] = np.select(
        [out["mfi"] > cfg["mfi"]["inflow_above"], out["mfi"] < cfg["mfi"]["outflow_below"]], ["inflow", "outflow"], "neutral"
    )
    out.loc[out["mfi"].isna(), "flow_state"] = None

    ma = cfg["volume"]["ma_period"]
    out["volume_ma"] = v.rolling(ma).mean()
    out["rel_volume"] = v / out["volume_ma"]
    up_bar = c >= df["open"]
    out["vol_confirm"] = ((out["rel_volume"] >= cfg["volume"]["confirm_rel_volume"]) & up_bar).astype("Int64")
    out.loc[out["rel_volume"].isna(), "vol_confirm"] = pd.NA
    new_high = c >= c.rolling(10).max()
    new_low = c <= c.rolling(10).min()
    out["vol_divergence"] = np.select(
        [new_high & (v < out["volume_ma"]), new_low & (v < 0.8 * out["volume_ma"])], ["bearish", "bullish"], None
    )

    out["atr"] = atr(h, l, c, cfg["atr_period"])
    out["atr_pct"] = out["atr"] / c * 100
    out["ema20"] = ema(c, 20)
    out["ema50"] = ema(c, 50)
    return out
