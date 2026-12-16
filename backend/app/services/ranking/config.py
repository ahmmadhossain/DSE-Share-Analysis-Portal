"""Settings of the ranking model. Environment variables override the defaults; nothing here is secret."""

from __future__ import annotations

import os


def _env(name: str, default: str) -> str:
    return os.getenv(name, default).strip()


# Run the daily Top 10 job after each DSE end-of-day update (follows AUTO_UPDATE unless set on its own).
RANK_AUTO = _env("RANK_AUTO", os.getenv("AUTO_UPDATE", "true")).lower() == "true"
# Re-run the walk-forward backtest and retrain when the production model is older than this many days.
RANK_RETRAIN_DAYS = int(_env("RANK_RETRAIN_DAYS", "7"))
# Length of the out-of-sample backtest, in trading sessions (~2 years).
RANK_BACKTEST_SESSIONS = int(_env("RANK_BACKTEST_SESSIONS", "490"))
# Rolling training window, in trading sessions (~2 years), and how often the walk-forward retrains.
RANK_TRAIN_SESSIONS = int(_env("RANK_TRAIN_SESSIONS", "500"))
RANK_RETRAIN_EVERY = int(_env("RANK_RETRAIN_EVERY", "42"))
# Assumed one-way trading cost (brokerage commission plus exchange, CDBL and other charges), in percent.
RANK_COST_PER_SIDE_PCT = float(_env("RANK_COST_PER_SIDE_PCT", "0.40"))
# DSE categories never picked (Z shares settle slowly and are often thinly traded). Comma-separated; empty = none.
RANK_EXCLUDE_CATEGORIES = [c.strip().upper() for c in _env("RANK_EXCLUDE_CATEGORIES", "Z").split(",") if c.strip()]
RANK_MIN_PRICE = float(_env("RANK_MIN_PRICE", "5"))
# One-day moves at or above this are treated as locked at the upper circuit limit (no sellers; cannot be bought).
RANK_LIMIT_UP_PCT = float(_env("RANK_LIMIT_UP_PCT", "9.5"))
RANK_TOP_N = int(_env("RANK_TOP_N", "10"))
RANK_RANDOM_TRIALS = int(_env("RANK_RANDOM_TRIALS", "1000"))
RANK_SEED = int(_env("RANK_SEED", "7"))

# Search space used by the nested (inner, past-only) selection. Each fold picks from these on its own validation window.
LIQUIDITY_CHOICES_MN = (1.0, 3.0, 10.0)  # 20-day median traded value, BDT million
GATE_CHOICES = (0.0, 0.55, 0.60)  # minimum calibrated P(beat the market) for a "high confidence" pick
ENSEMBLE_WEIGHTS = (0.3, 0.5, 0.7)  # weight of the linear model in the ensemble
HGB_VARIANTS = {
    "hgb_small": {"max_iter": 150, "learning_rate": 0.05, "max_leaf_nodes": 15, "min_samples_leaf": 400, "l2_regularization": 1.0},
    "hgb_large": {"max_iter": 250, "learning_rate": 0.04, "max_leaf_nodes": 31, "min_samples_leaf": 200, "l2_regularization": 1.0},
}
RIDGE_ALPHAS = (10.0, 100.0)
VALIDATION_SESSIONS = 63  # inner validation window (about 3 months), always before the test period
PURGE_SESSIONS = 2  # gap between training labels and the next window (the label looks one session ahead)
TRAIN_MIN_VALUE_MN = 0.5  # rows used for training: at least this 20-day median traded value
WARMUP_SESSIONS = 260  # history loaded before the first training day, for 52-week and 120-day features
