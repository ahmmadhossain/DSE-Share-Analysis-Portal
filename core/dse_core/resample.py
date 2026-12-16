"""Build Weekly/Monthly bars from Daily when a source does not provide them.
Week key = Sunday start (DSE trades Sun-Thu); month key = first day of month."""

from __future__ import annotations

import pandas as pd


def resample_ohlcv(daily: pd.DataFrame, timeframe: str) -> pd.DataFrame:
    if timeframe not in ("W", "M"):
        raise ValueError("only W and M can be derived from daily bars")
    d = daily.copy()
    dt = pd.to_datetime(d["datetime"])
    if timeframe == "W":
        key = dt - pd.to_timedelta((dt.dt.weekday + 1) % 7, unit="D")
    else:
        key = dt.dt.to_period("M").dt.to_timestamp()
    d["key"] = key.dt.strftime("%Y-%m-%d")
    g = d.groupby("key", sort=True)
    out = pd.DataFrame(
        {
            "datetime": g["key"].first(),
            "open": g["open"].first(),
            "high": g["high"].max(),
            "low": g["low"].min(),
            "close": g["close"].last(),
            "volume": g["volume"].sum(),
        }
    ).reset_index(drop=True)
    return out
