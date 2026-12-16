# Model evaluation (real DSE data)

> Produced by `train()` on **real DSE daily prices** from `dse_data.csv`: 413 active shares, the last 1,500 daily bars of each (`TRAIN_MAX_BARS`), 539,549 usable rows, 2014-06-17 → 2025-02-12, synthetic share 0%. Model version `20261209153616`. Retraining after new days arrive (Model page → Retrain, or `POST /api/v1/model/train`) will move these numbers; the Model page always shows the current report.

## Method

- **Task:** for each daily bar, will price reach +2 ATR before -1 ATR within 10 trading days (`success`), or hit the -1 ATR stop first (`stop_hit`)? Ties inside one bar count as stop (conservative).
- **Features (17, all causal):** RSI and slope, MACD histogram and slope, MFI, relative volume, ATR%, 1/5/20-day returns, EMA20/50 ratios, distance to last confirmed swing low/high in ATRs, position inside the last swing range (Fibonacci position), higher-low flag, lower-wick ratio. A test (`test_features_do_not_look_ahead`) proves no feature changes when future bars are removed.
- **Universe:** active, tradable codes only (equities and mutual funds); indices, treasury/corporate bonds and debentures are excluded.
- **Model:** scikit-learn `HistGradientBoostingClassifier` (depth 3, 200 iterations, L2 regularised) + Platt calibration on a later date slice.
- **Validation:** 4 chronological walk-forward folds over the last 50% of dates, expanding training window, a 10-date purge gap between train and test (labels look 10 bars ahead). No shuffling.
- **Baselines:** (1) constant base rate; (2) the rule-based Modern Model score from the live engine.
- **Gate:** the model may influence signals only if mean out-of-fold AUC >= 0.55 **and** Brier score < constant baseline. Otherwise it is shown for information only.

## Target `success` (out-of-fold base rate 25.4%)

| Method | AUC | Brier (lower better) | Log loss | Precision in top 10% |
|---|---|---|---|---|
| Gradient boosting, calibrated | 0.553 | 0.1909 | 0.5687 | 0.315 |
| Rule-score baseline | 0.520 | 0.2515 | 0.6967 | 0.317 |
| Constant base rate | 0.500 | 0.1906 | 0.5694 | 0.242 |

**Gate result: FAIL, informational only.**

| Fold | Test window | Test rows | Base rate | Model AUC | Rule AUC | Model Brier | Constant Brier |
|---|---|---|---|---|---|---|---|
| 1 | 2019-09-23 → 2021-03-02 | 107,026 | 28.8% | 0.549 | 0.537 | 0.2049 | 0.2060 |
| 2 | 2021-03-03 → 2022-06-27 | 116,146 | 29.5% | 0.531 | 0.528 | 0.2096 | 0.2083 |
| 3 | 2022-06-28 → 2023-10-15 | 110,855 | 21.6% | 0.539 | 0.525 | 0.1798 | 0.1736 |
| 4 | 2023-10-16 → 2025-02-12 | 124,268 | 22.2% | 0.594 | 0.490 | 0.1693 | 0.1747 |

Most confident wrong predictions (failure cases):

| Symbol | Date | Predicted P | Actual |
|---|---|---|---|
| DBH1STMF | 2021-04-08 | 0.866 | 0 |
| STANDARINS | 2021-04-08 | 0.832 | 0 |
| AFCAGRO | 2021-04-08 | 0.822 | 0 |
| SHASHADNIM | 2021-04-08 | 0.819 | 0 |
| PDL | 2021-04-08 | 0.816 | 0 |

## Target `stop_hit` (out-of-fold base rate 45.1%)

| Method | AUC | Brier (lower better) | Log loss | Precision in top 10% |
|---|---|---|---|---|
| Gradient boosting, calibrated | 0.614 | 0.2316 | 0.6516 | 0.591 |
| Rule-score baseline | 0.565 | 0.2498 | 0.6934 | 0.624 |
| Constant base rate | 0.500 | 0.2539 | 0.7010 | 0.479 |

**Gate result: PASS, may adjust signals.**

| Fold | Test window | Test rows | Base rate | Model AUC | Rule AUC | Model Brier | Constant Brier |
|---|---|---|---|---|---|---|---|
| 1 | 2019-09-23 → 2021-03-02 | 107,026 | 45.4% | 0.526 | 0.581 | 0.2556 | 0.2567 |
| 2 | 2021-03-03 → 2022-06-27 | 116,146 | 50.9% | 0.529 | 0.518 | 0.2546 | 0.2500 |
| 3 | 2022-06-28 → 2023-10-15 | 110,855 | 28.3% | 0.802 | 0.636 | 0.1656 | 0.2509 |
| 4 | 2023-10-16 → 2025-02-12 | 124,268 | 54.4% | 0.600 | 0.526 | 0.2505 | 0.2581 |

Most confident wrong predictions (failure cases):

| Symbol | Date | Predicted P | Actual |
|---|---|---|---|
| LRGLOBMF1 | 2024-01-22 | 0.977 | 0 |
| GP | 2024-03-05 | 0.977 | 0 |
| NORTHERN | 2024-01-21 | 0.976 | 0 |
| DSHGARME | 2024-01-21 | 0.974 | 0 |
| DELTALIFE | 2024-01-21 | 0.972 | 0 |

## What this means

- **`success` does not clear the gate.** AUC 0.553 is only slightly better than chance, and the calibrated Brier score is not better than always predicting the base rate. It is shown on the analysis page for information but never changes a signal. This is the expected outcome for daily-bar technical features on DSE.
- **`stop_hit` passes the gate on average, but read it with care.** Fold 3 (mid-2022 to late 2023) scores AUC 0.80 while the other folds sit near 0.53-0.55. That window largely overlaps the regulator's **floor-price period** (floors reimposed in July 2022 and lifted for most shares in January 2024), when many DSE prices sat at their floor and barely moved, which makes "will the stop be hit" unusually predictable from low volatility features. Outside that regime the edge is small. The gate passes on the 4-fold mean; if you want a stricter rule, require every fold to clear 0.55 (`passes_gate` in `model_service/model_app/training.py`).
- **Failure cases cluster on single dates** (for example 2021-04-08 for `success`, January 2024 for `stop_hit`): market-wide moves the features cannot anticipate. Rows on the same date are highly correlated, so the effective sample is far smaller than the row count.
- **Data caveats:** the historical file is back-adjusted for bonus/rights issues; new days from the DSE archive are adjusted by the updater when DSE resets the previous close. Cash dividends are not adjusted. Labels ignore transaction costs, circuit breakers and T+2 settlement.
- **Known limitations:** pooled model across shares (no per-share tuning), overlapping 10-day labels make folds correlated, and 4 folds give wide uncertainty.
