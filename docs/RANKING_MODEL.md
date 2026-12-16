# Top 10 ranking model

Our own model ranks every eligible DSE share each evening by its expected return in the **next session relative to
the market average**. The ten best-ranked shares are stored as that day's list, unchanged forever, and judged
automatically once the next session's prices arrive. Code: `backend/app/services/ranking/`; page: **Top 10 Ranking**;
API: [API.md](API.md#top-10-ranking).

> Statistical ranking for research and decision support, **not investment advice**. Next-session moves are mostly
> noise, correlation is not causation, and a model that beat the market in the past can fail in the future.

## How it works

| Step | What happens |
|---|---|
| Universe | Every equity (`EQ`) laid on the market calendar (sessions in which at least 100 equities traded); a session without trades appears with volume 0 and an unchanged price. Delisted shares stay in the history, so the backtest has no survivorship bias |
| Features (66 + their market ranks) | Indicator engine (RSI and slope, MACD histogram and slope, MFI, ATR %, EMA20/50), market structure and Fibonacci (distance from the last swing low/high in ATR, position in the last swing, higher low, wick rejection), returns over 1/3/5/10/20/60/120 sessions, opening gap, open-to-close move, close within the day's range, volatility, liquidity (median traded value), volume vs its averages, days without trades, distance from the 52-week high/low, Bollinger position, consecutive up days, closed at the upper limit, sector returns and the share's return against its sector, category A/Z, market regime (average return, breadth, dispersion and volatility of the liquid market) and announcements (count, tone, recent results or dividend). Each stock-level feature also enters as its within-day percentile |
| No look-ahead | A feature on day *t* uses prices up to *t* and announcements published **before** *t*; market and sector features use day *t*'s cross-section only. `tests/test_ranking.py` recomputes the features with the data cut at *t* and requires identical values |
| Target | The share's within-day percentile of its close-to-close return to the **next** session (training universe: traded that day, 20-day median value at least BDT 0.5 mn). A share that does not trade in the next session counts as unchanged |
| Models | `ridge`: regularised linear model on the within-day percentiles (two feature sets: with and without announcements; two penalties). `hgb_small` / `hgb_large`: scikit-learn histogram gradient boosting (the LightGBM algorithm, no extra native library) on raw values, percentiles and the market regime. `ensemble`: weighted average of the ridge and boosting percentiles (ridge weight 0.3/0.5/0.7) |
| Eligible for the list | Traded that day; 20-day median traded value at or above the chosen floor (BDT 1, 3 or 10 mn); not closed at the upper circuit limit (a one-day rise of 9.5% or more, `RANK_LIMIT_UP_PCT`: usually no sellers); price at least BDT 5; not category Z (`RANK_EXCLUDE_CATEGORIES`); for the live list, still active |
| Probabilities | `P(beats market)` and `P(rises)` come from isotonic calibration of the within-day percentile on the validation window, so they say how often shares ranked that high actually did so |
| Reasons | For each pick, every feature (with its percentile) is set to the day's median and the change in the combined score is measured; the three that raised the score most and the one that lowered it most are shown |

## Model selection and the 2-year walk-forward backtest

The last 490 sessions (about two years, `RANK_BACKTEST_SESSIONS`) are split into blocks of 42 sessions
(`RANK_RETRAIN_EVERY`). For each block:

1. Take the 500 sessions (`RANK_TRAIN_SESSIONS`) that end three sessions before the block (a purge gap, because the
   label looks one session ahead).
2. Inside those, hold out the last 63 sessions as validation (after another purge gap) and fit every candidate on the
   older part.
3. Choose ridge feature set and penalty, booster size and ensemble weight by mean daily **rank IC** on validation;
   then the liquidity floor by the validation Top 10's excess return **after costs**; then the confidence gate
   (0, 0.55 or 0.60 on `P(beats market)`) by the excess return of the picks above it; and calibrate probabilities.
4. Refit the chosen model on all 500 sessions and rank every day of the block.

Nothing from a block or later reaches its model, so every backtest number is out of sample. The search space is fixed
in `ranking/config.py`; the choices each block made are stored with the backtest (page: *Backtest → Retrains*).

### Benchmarks and metrics

* **Market average**: equal-weighted next-session return of the liquid market (the training universe), and a version
  weighted by traded value. The DSEX index is stored only up to February 2025, so it is reported for the days it covers.
* **Random picks**: 1,000 strategies that pick 10 eligible shares at random every day; the p-value is the share of
  them that did at least as well.
* Prediction rate (share of picks that beat the market average) against the random-pick level, share of picks that
  rose, precision against the day's top decile, daily rank IC with t-statistic, bootstrap 95% interval of the daily
  excess return, cumulative return, maximum drawdown, daily turnover.
* **Costs**: `RANK_COST_PER_SIDE_PCT` (default 0.40% per buy or sell: brokerage commission plus exchange, CDBL and
  other charges) charged on the part of the list that changes each day.
* **Buying at the next open**: the list is made after the close, so the return from the next open to the next close
  is reported too.

## Results (real DSE data, walk-forward, 28 Nov 2024 → 14 Dec 2026, 490 sessions, 4,900 picks)

| Measure | Top 10 | Yardstick |
|---|---|---|
| Prediction rate (picks beating the market average next session) | **54.1%** | 43.9% for a random eligible share |
| Picks that rose next session | 49.8% | 43.0% for a random eligible share |
| Average next-session return, close to close | +0.42% a day | market average +0.06% (by traded value −0.01%); random 10: +0.06% (95th percentile +0.10%) |
| On the 61 days the stored DSEX covers | +0.23% a day | DSEX +0.02% a day |
| Excess over the market, close to close | **+0.36% a day** (95% interval +0.29% to +0.43%, p < 0.001 vs random) | 0 |
| Days the list beat the market | 66% | |
| Mean daily rank IC | 0.17 (t = 27.9, positive on 90% of days) | 0 |
| Picks landing in the day's top 10% | 10.5% | 10% |
| Daily turnover | 74% of the list | |
| High-confidence picks only (61% of picks) | 54.9% beat the market, +0.39% a day | |
| **After 0.40% costs per side** | **−0.23% a day against the market** (−0.17% a day absolute) | |
| **Bought at the next open, sold at the next close** | **−0.09% a day** | |

**What this means, honestly.** The model orders shares by their next close far better than chance, and the result
is statistically significant. But almost all of that edge is in the move from today's close to the next open: when
the list can first be acted on (the next open), the picks on average fell during the session. And because three
quarters of the list changes every day, trading it daily costs more than it earns. So the list is useful as a
statistically grounded **ranking and watchlist** (which shares the market is likely to favour next), not as a
day-trading strategy. Treat the probabilities as calibrated frequencies, not promises; the edge may shrink as
conditions change, which is why the live prediction rate is tracked separately from the backtest.

The page and `GET /api/v1/ranking/backtest` always show the numbers of the model in production; they change with each
retrain.

## Daily operation and model upgrades

* After each DSE end-of-day update (the backend's scheduler, 15:30 Dhaka time), and every 3 hours as a fallback, the
  ranking job (1) judges every stored list whose next session has arrived, (2) retrains if the production model is
  `RANK_RETRAIN_DAYS` (7) days old or missing, and (3) stores the Top 10 of the latest session if it is not stored yet.
* `top10_predictions` rows are written once; SQLite triggers refuse any later update or delete. Outcomes go to
  `top10_outcomes`, computed from the consistently back-adjusted prices, so a bonus issue in between is not a loss.
* **Promotion rule**: every retrain re-runs the full walk-forward backtest (with the selection above) and fits a
  candidate on the latest 500 sessions. The first model goes live even without a proven edge (the page says so). A
  later candidate replaces the production model only if it beats the market average and random picks out of sample
  **and** its net excess return is at least the current model's on the days both backtests cover. Otherwise it is
  stored as `rejected` with the reason. Every version keeps its settings, its training window, the backtest that
  justified it and the decision (`rank_models`, page *Model versions*).
* Job state and errors: `GET /api/v1/ranking/status` and the top of the page.

## Resources

A retrain takes about 5 minutes on a PC (one CPU thread) and peaks at about 0.9 GB of memory with the default 500
training sessions. On a 1 GB server set `RANK_TRAIN_SESSIONS=250` (about half the memory) or `RANK_AUTO=false`
and train on demand. Making and judging the daily list takes about 15 seconds.

## Limitations

* The target and the prediction rate use the DSE closing price, which is not a price anyone could trade the next
  morning; see the next-open and after-cost rows above.
* One session is a very short horizon; most of the movement is noise, and the edge is an average over hundreds of days.
* Circuit limits are approximated by one threshold; the actual DSE bands differ by price level and have changed over time.
* Announcement features only cover the years for which the DSE company pages hold announcements (mostly 2024 onward).
* No short selling, settlement delays (T+2, longer for category Z) or order-book depth are modelled.
