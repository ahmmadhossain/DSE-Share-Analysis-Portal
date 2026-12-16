"""Causal features and the next-session target for every share on every trading day.

Look-ahead rules (checked by tests/test_ranking.py):
  * a feature on day t uses only prices and volumes up to and including day t, and news published before day t;
  * the target is the close-to-close return from day t to the share's NEXT trading session, and appears nowhere else;
  * market and sector features on day t are cross-sections of day-t values only.

Every share is laid on the market calendar (days on which at least MARKET_DAY_MIN_CODES equities traded), so a day on
which a share did not trade appears with volume 0 and an unchanged price, as it would to an investor. Shares that were
later delisted stay in the history (no survivorship bias)."""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta

import numpy as np
import pandas as pd

from dse_core.features import build_features

from . import config

MARKET_DAY_MIN_CODES = 100
MAX_ABS_RETURN = 0.35  # a larger one-session move is a data error or an unrecorded corporate action: no label

# Stock-level features computed from the share's own history (dse_core.features plus the ones below).
CORE_FEATURES = [
    "rsi",
    "rsi_slope",
    "macd_hist_n",
    "macd_hist_slope_n",
    "mfi",
    "rel_volume",
    "atr_pct",
    "ema_ratio",
    "close_to_ema50",
    "dist_low_atr",
    "dist_high_atr",
    "fib_pos",
    "higher_low",
    "wick_ratio",
]
OWN_FEATURES = [
    "ret_1",
    "ret_3",
    "ret_5",
    "ret_10",
    "ret_20",
    "ret_60",
    "ret_120",
    "gap",
    "intraday",
    "close_pos",
    "vol_20",
    "log_value_20",
    "value_trend",
    "rel_volume_5",
    "zero_days_20",
    "dist_52w_high",
    "dist_52w_low",
    "bb_pos",
    "log_price",
    "up_streak",
    "limit_up",
]
SECTOR_FEATURES = ["sector_ret_5", "sector_ret_20", "sector_rel_5", "sector_rel_20"]
MARKET_FEATURES = ["mkt_ret_1", "mkt_ret_5", "mkt_ret_20", "breadth_1", "breadth_5", "mkt_vol_20", "dispersion_1", "dow"]
NEWS_FEATURES = ["news_cnt_5", "news_sent_5", "earnings_10", "dividend_10", "days_since_news"]
CATEGORY_FEATURES = ["cat_a", "cat_z"]
STOCK_FEATURES = CORE_FEATURES + OWN_FEATURES + SECTOR_FEATURES + CATEGORY_FEATURES
# Cross-sectional percentile ranks (0..1 within each day): what the linear model uses, and extra inputs for the trees.
RANKED = [f for f in STOCK_FEATURES + NEWS_FEATURES if f not in CATEGORY_FEATURES]

LABELS = {
    "rsi": "RSI(14)",
    "rsi_slope": "RSI change over 3 days",
    "macd_hist_n": "MACD histogram",
    "macd_hist_slope_n": "MACD histogram slope",
    "mfi": "Money flow index",
    "rel_volume": "Volume vs 20-day average",
    "atr_pct": "Volatility (ATR %)",
    "ema_ratio": "EMA20 vs EMA50",
    "close_to_ema50": "Price vs EMA50",
    "dist_low_atr": "Distance above last swing low (ATR)",
    "dist_high_atr": "Distance below last swing high (ATR)",
    "fib_pos": "Position in the last swing (Fibonacci)",
    "higher_low": "Higher low in place",
    "wick_ratio": "Lower-wick rejection",
    "ret_1": "1-day return",
    "ret_3": "3-day return",
    "ret_5": "5-day return",
    "ret_10": "10-day return",
    "ret_20": "20-day return",
    "ret_60": "60-day return",
    "ret_120": "120-day return",
    "gap": "Opening gap",
    "intraday": "Open-to-close move",
    "close_pos": "Close within the day's range",
    "vol_20": "20-day return volatility",
    "log_value_20": "Liquidity (median traded value)",
    "value_trend": "Traded value, 5 vs 20 days",
    "rel_volume_5": "5-day volume vs 20-day",
    "zero_days_20": "Days without trades (20)",
    "dist_52w_high": "Distance from 52-week high",
    "dist_52w_low": "Distance above 52-week low",
    "bb_pos": "Position in Bollinger band",
    "log_price": "Price level",
    "up_streak": "Consecutive up days",
    "limit_up": "Closed at the upper limit",
    "sector_ret_5": "Sector 5-day return",
    "sector_ret_20": "Sector 20-day return",
    "sector_rel_5": "5-day return vs sector",
    "sector_rel_20": "20-day return vs sector",
    "cat_a": "Category A",
    "cat_z": "Category Z",
    "news_cnt_5": "Announcements in the last 5 days",
    "news_sent_5": "Tone of recent announcements",
    "earnings_10": "Recent earnings announcement",
    "dividend_10": "Recent dividend announcement",
    "days_since_news": "Days since last announcement",
}


def label(feature: str) -> str:
    base = feature[:-3] if feature.endswith("_xr") else feature
    return LABELS.get(base, base) + (" (rank in market)" if feature.endswith("_xr") else "")


# --------------------------------------------------------------------------------------------- calendar
def market_days(conn: sqlite3.Connection, since: str | None = None) -> list[str]:
    """Trading sessions: dates on which at least MARKET_DAY_MIN_CODES equities traded, oldest first."""
    rows = conn.execute(
        """SELECT o.datetime FROM ohlcv o JOIN tickers t ON t.symbol=o.symbol
           WHERE o.timeframe='D' AND t.industry='EQ' AND o.datetime >= ? AND o.source NOT IN ('synthetic','derived')
           GROUP BY o.datetime HAVING COUNT(*) >= ? ORDER BY o.datetime""",
        (since or "1900-01-01", MARKET_DAY_MIN_CODES),
    ).fetchall()
    return [r[0][:10] for r in rows]


def next_session(days: list[str], day: str) -> str | None:
    i = int(np.searchsorted(np.array(days), day, side="right"))
    return days[i] if i < len(days) else None


# --------------------------------------------------------------------------------------------- loading
def _load_bars(conn: sqlite3.Connection, symbol: str, start: str, end: str) -> pd.DataFrame:
    """One equity's daily bars (read share by share, which keeps memory flat on a small server)."""
    rows = conn.execute(
        """SELECT symbol, substr(datetime,1,10), open, high, low, close, volume FROM ohlcv
           WHERE symbol=? AND timeframe='D' AND datetime >= ? AND datetime <= ? AND source NOT IN ('synthetic','derived')
           ORDER BY datetime""",
        (symbol, start, end),
    ).fetchall()
    cols = ["symbol", "date", "open", "high", "low", "close", "volume"]
    df = pd.DataFrame.from_records(rows, columns=cols)
    return df.astype(dict.fromkeys(cols[2:], "float64")) if len(df) else df


def _ticker_meta(conn: sqlite3.Connection) -> dict[str, tuple]:
    rows = conn.execute("SELECT symbol, sector, category, is_active FROM tickers WHERE industry='EQ'").fetchall()
    return {r[0]: (r[1], r[2], r[3]) for r in rows}


def _load_news(conn: sqlite3.Connection, start: str) -> pd.DataFrame:
    try:
        return pd.read_sql_query(
            "SELECT symbol, published_date AS date, event_type, sentiment FROM company_news WHERE published_date >= ?",
            conn,
            params=(start,),
        )
    except Exception:  # very old database without the news tables
        return pd.DataFrame(columns=["symbol", "date", "event_type", "sentiment"])


def _on_calendar(g: pd.DataFrame, cal: pd.Index, meta: tuple) -> pd.DataFrame:
    """One share's bars on every trading session from its first to its last bar; missing sessions = no trade."""
    symbol = g["symbol"].iloc[0]
    g = g.drop(columns="symbol").drop_duplicates("date").set_index("date")
    span = cal[(cal >= g.index[0]) & (cal <= g.index[-1])]
    g = g.reindex(span)
    missing = g["close"].isna()
    g["close"] = g["close"].ffill()
    for c in ("open", "high", "low"):
        g[c] = g[c].where(~missing, g["close"])
    g["volume"] = g["volume"].fillna(0.0)
    g = g.reset_index(names="date")
    g.insert(0, "symbol", symbol)
    g["sector"], g["category"], g["is_active"] = meta
    return g


def _own_features(g: pd.DataFrame) -> pd.DataFrame:
    c, o, h, lo, v = g["close"], g["open"], g["high"], g["low"], g["volume"]
    r1 = c.pct_change(1)
    f = pd.DataFrame(index=g.index)
    for n in (1, 3, 5, 10, 20, 60, 120):
        f[f"ret_{n}"] = c.pct_change(n)
    f["gap"] = o / c.shift(1) - 1
    f["intraday"] = c / o - 1
    rng = (h - lo).replace(0, np.nan)
    f["close_pos"] = ((c - lo) / rng).fillna(0.5)
    f["vol_20"] = r1.rolling(20).std()
    value = c * v / 1e6
    f["value_20"] = value.rolling(20).median()
    f["log_value_20"] = np.log1p(f["value_20"])
    f["value_trend"] = np.log1p(value.rolling(5).mean()) - np.log1p(value.rolling(20).mean())
    f["rel_volume_5"] = v.rolling(5).mean() / v.rolling(20).mean().replace(0, np.nan)
    f["zero_days_20"] = (v <= 0).astype(float).rolling(20).sum()
    f["dist_52w_high"] = c / c.rolling(250, min_periods=120).max() - 1
    f["dist_52w_low"] = c / c.rolling(250, min_periods=120).min() - 1
    mid, sd = c.rolling(20).mean(), c.rolling(20).std(ddof=0)
    f["bb_pos"] = ((c - mid) / (2 * sd.replace(0, np.nan))).clip(-3, 3)
    f["log_price"] = np.log(c)
    up = (r1 > 0).astype(int)
    f["up_streak"] = up.groupby((up == 0).cumsum()).cumsum().astype(float)
    f["limit_up"] = (r1 * 100 >= config.RANK_LIMIT_UP_PCT).astype(float)
    return f


KEEP_FLOAT64 = {"fwd_ret", "fwd_open_ret"}


def _share_frame(g: pd.DataFrame, cal: pd.Index, keep_from: str, meta: tuple) -> pd.DataFrame:
    """One share's features and target, from `keep_from` on (earlier rows only served as warm-up). float32 keeps a
    full-market panel of ~4 years within a few hundred MB."""
    g = _on_calendar(g, cal, meta)
    core = build_features(g[["date", "open", "high", "low", "close", "volume"]].rename(columns={"date": "datetime"}))
    out = pd.concat([g, core[CORE_FEATURES], _own_features(g)], axis=1)
    # Target: close-to-close return to the next session (0 when the share did not trade then: it could not be sold).
    nxt = g["close"].shift(-1)
    out["fwd_ret"] = nxt / g["close"] - 1
    out["fwd_open_ret"] = nxt / g["open"].shift(-1) - 1  # buy at the next open, sell at the next close
    out["next_traded"] = (g["volume"].shift(-1) > 0).astype(float).where(nxt.notna())
    out.loc[out["next_traded"] == 0, "fwd_open_ret"] = 0.0
    bad = out["fwd_ret"].abs() > MAX_ABS_RETURN
    out.loc[bad, ["fwd_ret", "fwd_open_ret"]] = np.nan
    out = out[out["date"] >= keep_from].replace([np.inf, -np.inf], np.nan)
    floats = [c for c in out.columns if out[c].dtype == np.float64 and c not in KEEP_FLOAT64]
    return out.astype(dict.fromkeys(floats, "float32"))


def _news_features(panel: pd.DataFrame, news: pd.DataFrame) -> pd.DataFrame:
    """Per (symbol, date): announcements published strictly BEFORE that date."""
    out = pd.DataFrame(0.0, index=panel.index, columns=NEWS_FEATURES)
    out["days_since_news"] = 60.0
    if news.empty:
        return out
    news = news.dropna(subset=["date"]).copy()
    news["d"] = pd.to_datetime(news["date"].str[:10], errors="coerce")
    news = news.dropna(subset=["d"])
    pdates = pd.to_datetime(panel["date"])
    for sym, idx in panel.groupby("symbol").groups.items():
        n = news[news["symbol"] == sym]
        if n.empty:
            continue
        nd = n["d"].to_numpy(dtype="datetime64[D]")
        order = np.argsort(nd)
        nd, sent = nd[order], n["sentiment"].to_numpy(dtype=float)[order]
        earn = (n["event_type"].to_numpy() == "earnings")[order].astype(float)
        div = (n["event_type"].to_numpy() == "dividend")[order].astype(float)
        cs_n = np.concatenate([[0], np.cumsum(np.ones(len(nd)))])
        cs_s = np.concatenate([[0], np.cumsum(np.nan_to_num(sent))])
        cs_e, cs_d = np.concatenate([[0], np.cumsum(earn)]), np.concatenate([[0], np.cumsum(div)])
        d = pdates.loc[idx].to_numpy(dtype="datetime64[D]")
        hi = np.searchsorted(nd, d, side="left")  # items strictly before d
        lo5 = np.searchsorted(nd, d - np.timedelta64(5, "D"), side="left")
        lo10 = np.searchsorted(nd, d - np.timedelta64(10, "D"), side="left")
        cnt5 = cs_n[hi] - cs_n[lo5]
        out.loc[idx, "news_cnt_5"] = cnt5
        out.loc[idx, "news_sent_5"] = np.where(cnt5 > 0, (cs_s[hi] - cs_s[lo5]) / np.maximum(cnt5, 1), 0.0)
        out.loc[idx, "earnings_10"] = ((cs_e[hi] - cs_e[lo10]) > 0).astype(float)
        out.loc[idx, "dividend_10"] = ((cs_d[hi] - cs_d[lo10]) > 0).astype(float)
        last = np.where(hi > 0, nd[np.maximum(hi - 1, 0)], np.datetime64("NaT"))
        days = (d - last).astype("timedelta64[D]").astype(float)
        out.loc[idx, "days_since_news"] = np.where(np.isnan(days), 60.0, np.minimum(days, 60.0))
    return out


def _market_frame(panel: pd.DataFrame) -> pd.DataFrame:
    """Per day: average return, breadth and dispersion of the liquid market, and their recent averages (past only)."""
    liquid = (panel["volume"] > 0) & (panel["value_20"] >= config.TRAIN_MIN_VALUE_MN)
    r = panel.loc[liquid, ["date", "ret_1"]]
    r = r.assign(sgn=np.sign(r["ret_1"]))
    by_day = r.groupby("date")
    mkt = pd.DataFrame({"mkt_ret_1": by_day["ret_1"].mean(), "breadth_1": by_day["sgn"].mean(), "dispersion_1": by_day["ret_1"].std()})
    mkt = mkt.sort_index()
    mkt["mkt_ret_5"] = mkt["mkt_ret_1"].rolling(5).sum()
    mkt["mkt_ret_20"] = mkt["mkt_ret_1"].rolling(20).sum()
    mkt["breadth_5"] = mkt["breadth_1"].rolling(5).mean()
    mkt["mkt_vol_20"] = mkt["mkt_ret_1"].rolling(20).std()
    return mkt


def _cross_section(panel: pd.DataFrame, news: pd.DataFrame, mkt: pd.DataFrame) -> pd.DataFrame:
    """Market, sector, category and within-day rank features (new columns, float32): each day uses that day's values."""
    liquid = (panel["volume"] > 0) & (panel["value_20"] >= config.TRAIN_MIN_VALUE_MN)
    out = {c: panel["date"].map(mkt[c]).to_numpy(dtype=np.float32) for c in mkt.columns}
    out["dow"] = pd.to_datetime(panel["date"]).dt.dayofweek.to_numpy(dtype=np.float32)
    key = panel["date"] + "|" + panel["sector"].fillna("Unknown").astype(str)
    sec = panel[liquid].groupby(key[liquid])[["ret_5", "ret_20"]].median()
    for n in (5, 20):
        out[f"sector_ret_{n}"] = key.map(sec[f"ret_{n}"]).to_numpy(dtype=np.float32)
        out[f"sector_rel_{n}"] = panel[f"ret_{n}"].to_numpy(dtype=np.float32) - out[f"sector_ret_{n}"]
    del key
    cat = panel["category"].fillna("")
    out["cat_a"] = (cat == "A").to_numpy(dtype=np.float32)
    out["cat_z"] = (cat == "Z").to_numpy(dtype=np.float32)
    dates = panel["date"].to_numpy()
    for c in RANKED:
        src = out[c] if c in out else news[c].to_numpy() if c in news else panel[c].to_numpy()
        values = pd.Series(src, index=panel.index)
        out[f"{c}_xr"] = values.groupby(dates).rank(pct=True).to_numpy(dtype=np.float32)
    df = pd.DataFrame(out, index=panel.index)
    with np.errstate(invalid="ignore"):
        return df.where(np.isfinite(df))


def build_panel(conn: sqlite3.Connection, first_day: str, last_day: str | None = None) -> pd.DataFrame:
    """Features and targets for every equity on every session from `first_day` to `last_day` (default: latest).
    History before `first_day` is loaded only as warm-up for the rolling windows."""
    days = market_days(conn)
    if not days:
        return pd.DataFrame()
    i0 = max(0, int(np.searchsorted(np.array(days), first_day)) - config.WARMUP_SESSIONS)
    start = days[i0]
    end = last_day or days[-1]
    cal = pd.Index([d for d in days if start <= d <= end])
    on_cal = set(cal)
    # Market features need ~20 sessions before first_day; older rows are dropped share by share to save memory.
    keep_from = days[max(0, int(np.searchsorted(np.array(days), first_day)) - 25)]
    frames = []
    for sym, meta in _ticker_meta(conn).items():
        g = _load_bars(conn, sym, start, end + " 23:59:59")
        g = g[g["date"].isin(on_cal)] if len(g) else g
        if len(g) >= 30 and g["date"].iloc[-1] >= keep_from:
            f = _share_frame(g, cal, keep_from, meta)
            if len(f):
                frames.append(f)
    if not frames:
        return pd.DataFrame()
    panel = pd.concat(frames, ignore_index=True)
    del frames
    # The label of the very last session is unknown until the next session's prices arrive.
    panel.loc[panel["date"] == end, ["fwd_ret", "fwd_open_ret", "next_traded"]] = np.nan
    mkt = _market_frame(panel)
    panel = panel[panel["date"] >= first_day].reset_index(drop=True)
    news_since = (date.fromisoformat(first_day) - timedelta(days=15)).isoformat()
    news = _news_features(panel, _load_news(conn, news_since)).astype("float32")
    xs = _cross_section(panel, news, mkt)
    panel = pd.concat([panel, news, xs], axis=1)
    del news, xs
    _release_memory()
    return panel


def _release_memory() -> None:
    """Hand freed heap back to the operating system (glibc keeps it otherwise), so a training run does not leave the
    long-running API process hundreds of MB larger."""
    try:
        import ctypes

        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except (OSError, AttributeError):  # not glibc (e.g. Windows, macOS, musl)
        pass


def all_features() -> list[str]:
    return STOCK_FEATURES + NEWS_FEATURES + MARKET_FEATURES + [f"{c}_xr" for c in RANKED]


def add_targets(panel: pd.DataFrame) -> pd.DataFrame:
    """Training labels per day on the training universe: excess return over the day's average and its percentile.
    Adds the columns in place (the panel can be large) and returns it."""
    train = panel["fwd_ret"].notna() & (panel["volume"] > 0) & (panel["value_20"] >= config.TRAIN_MIN_VALUE_MN)
    p = panel
    p["in_train"] = train
    p["excess"] = np.nan
    p["target"] = np.nan
    g = p[train].groupby("date")["fwd_ret"]
    p.loc[train, "excess"] = p.loc[train, "fwd_ret"] - g.transform("mean")
    p.loc[train, "target"] = g.rank(pct=True) - 0.5
    return p
