"""Default parameters. Every tunable number lives here so engines contain no magic constants."""

from copy import deepcopy

TIMEFRAMES = ("M", "W", "D", "H")
TIMEFRAME_LABELS = {"M": "Monthly", "W": "Weekly", "D": "Daily", "H": "Hourly"}
MIN_BARS = {"M": 30, "W": 60, "D": 120, "H": 100}  # below this a timeframe is skipped
# Most recent bars fed to the engines per timeframe (None = all). The DSE CSV goes back to 2000; analysing
# ~6 years of daily bars keeps a full-market scan fast while leaving ample warm-up for every indicator.
ANALYSIS_BARS = {"M": None, "W": 520, "D": 1500, "H": 1000}
# DSE trading codes: letters, digits and . _ & - plus parentheses (e.g. "AMCL(PRAN)").
SYMBOL_PATTERN = r"^[A-Z0-9._&()-]{1,20}$"

DEFAULTS = {
    "rsi": {"period": 14, "oversold": 30, "overbought": 70},
    "macd": {"fast": 12, "slow": 26, "signal": 9},
    "mfi": {"period": 14, "inflow_above": 60, "outflow_below": 40},
    "volume": {"ma_period": 20, "confirm_rel_volume": 1.2},
    "atr_period": 14,
    "structure": {"pivot_window": 5, "wick_rejection_ratio": 0.5},
    "fibonacci": {"retracement": [0.236, 0.382, 0.5, 0.618, 0.786], "extension": [1.272, 1.618], "zone_tolerance_pct": 1.0},
    "weights_version": "v1",
    "weights": {"trend": 0.25, "momentum": 0.20, "flow": 0.10, "volume": 0.10, "fib_confluence": 0.15, "trading_models": 0.20},
    "risk_penalty_max": 30.0,
    "action_thresholds": {"buy": 65.0, "watchlist": 50.0, "sell": 35.0},
    "risk": {
        "risk_per_trade_pct": 1.0,
        "stop_buffer_pct": 0.5,
        "min_avg_daily_value_bdt_mn": 5.0,
        "high_volatility_atr_pct": 5.0,
        "max_stop_atr": 3.0,
        "min_stop_atr": 0.5,
    },
    "portfolio": {"max_holdings": 10, "max_position_pct": 15.0, "max_sector_pct": 35.0, "allocation_mode": "confidence_weighted"},
    "label": {"horizon_bars": 10, "target_atr": 2.0, "stop_atr": 1.0},
    "ai": {"edge_clip": [0.7, 1.3]},
}


def get_config(overrides: dict | None = None) -> dict:
    cfg = deepcopy(DEFAULTS)
    for k, v in (overrides or {}).items():
        if isinstance(v, dict) and isinstance(cfg.get(k), dict):
            cfg[k].update(v)
        else:
            cfg[k] = v
    return cfg
