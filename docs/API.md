# API documentation

Interactive docs (OpenAPI/Swagger) are served by the running backend at `/docs`. Base URL below: `http://localhost:8000`.
All responses are JSON. Errors use `{"detail": "..."}` with status `404` (unknown), `413` (upload too large), `422` (invalid input), `503` (model service down).
Every response carries an `X-Request-ID` header that also appears in the backend logs.
Examples are shortened with `...`. Data: real DSE daily prices (dse_data.csv + daily updates from www.dse.com.bd).

## GET /health
Liveness of the backend plus reachability of the model service (the app keeps working without it).
```json
{"status": "ok", "model": {"reachable": true, "model_loaded": true}}
```

## GET /api/v1/tickers
Query: `tradable_only` (default `true`: no indices/bonds), `include_inactive` (default `false`: only codes traded in the last 120 days). `include_indices` (default `false`) puts the DSEX (`00DSEX`) and DS30 (`00DS30`) indices at the top of the list, in that order, even when they are inactive (DSES and DSMEX are not listed); the home page uses it and opens on DSEX.
```json
{"tickers": [{"symbol": "GP", "name": null, "sector": "Telecommunication", "category": "A", "asset_type": "EQ", "is_active": 1,
              "daily_bars": 3615, "last_date": "2025-02-25"}, ...],
 "synthetic_rows": 0, "last_date": "2025-02-26"}
```

## GET /api/v1/data/status
How current the data is and what the updater is doing.
```json
{"first_date": "2000-01-01", "last_date": "2025-02-26", "today": "2026-12-09", "days_behind": 651, "is_current": false,
 "rows_by_source": {"dse_csv": 1380950}, "active_symbols": 455, "total_symbols": 464, "adjustments": 0,
 "last_run": {"id": 1, "kind": "csv", "status": "ok", "rows_written": 1380950, "message": "dse_data.csv: 464 symbols 2000-01-01..2025-02-26", ...},
 "updater": {"running": false, "message": "idle", "last_result": null}}
```

## POST /api/v1/data/update
Starts a background fetch from the DSE day-end archive, from a few days before the last stored date up to today
(Asia/Dhaka). Optional body: `{"end_date": "2026-12-31", "start_date": "2025-02-20"}` (end is capped at today). Status `202`.
```json
{"status": "started", "message": "update started; poll GET /api/v1/data/status"}
```
Returns `{"status": "busy"}` if an update is already running. The finished result appears in `/data/status` →
`updater.last_result`: `rows_written`, `symbols`, `new_symbols`, `skipped_no_trade`, `adjustments` (bonus/rights back-adjustments), `index_rows_added` / `index_rows_updated` / `index_last_date` (DSEX and DS30 from the DSE market summary; `index_error` if that part failed, which does not fail the share update),
`last_date`, `seconds`. The same code runs daily from the backend's scheduler and from `scripts/update_dse_data.py`.

## POST /api/v1/data/import-dse-file
(Re)imports the historical file mounted at `DSE_CSV_PATH`. Idempotent.
```json
{"rows_in": 1381571, "dropped_non_positive": 48, "dropped_zero_volume": 573, "repaired_high_low": 1461, "rows_out": 1380950,
 "symbols": 464, "date_from": "2000-01-01", "date_to": "2025-02-26", "rows_written": 1380950, "seconds": 18.3, ...}
```

## POST /api/v1/data/sync
Fetches daily history from the StockChartBD free API (`endpoint=history`), one provider request per symbol (provider limit 120/hour per IP; the backend keeps its own budget of 100/hour and stops with `rate_limited` instead of exceeding it). Body: `symbols` (1-100 codes, required), `limit` (20-2000 bars, default 500).
```json
{"symbols": ["GP", "BRACBANK"], "limit": 500}
```
Response shape (illustrative, **not yet run against the live provider**):
```json
{"run_id": 3, "rows_written": 500, "rows_rejected": 0,
 "results": [{"symbol": "GP", "status": "ok", "rows_written": 500, "rows_rejected": 0},
             {"symbol": "BRACBANK", "status": "error", "detail": "row is missing ['volume']; keys seen: [...]. Update ALIASES in stockchartbd.py."}]}
```
`status` is `ok`, `error` or `rate_limited`. One failing symbol never aborts the others. `422` for invalid codes.

## POST /api/v1/data/import
Multipart upload, field `file`: CSV of **daily** bars with columns `symbol,date,open,high,low,close,volume` (optional `name,sector`), or the DSE layout `Date,Scrip,Open,High,Low,Close,Volume` (cleaned like dse_data.csv). The body is streamed to a temporary file in 1 MiB chunks, so size costs disk, not memory. Limit: `MAX_UPLOAD_BYTES` (default 300 MB), which accepts the complete dse_data.csv (~90 MB, 1.38 M rows). A DSE-layout file larger than `SMALL_UPLOAD_BYTES` (default 5 MB) goes through the same vectorised bulk importer as `/data/import-dse-file` (about 20-60 s for the full file, plus the response then also carries `date_from`, `date_to`, `seconds` and the cleaning counts); smaller files and the generic layout are validated row by row (max 200,000 rows). Every write is an upsert on symbol + date, so re-uploading a file never duplicates rows and newer days in the database are kept. Invalid rows (bad date, high < low, non-positive price, ...) are rejected and counted, valid rows are upserted.
```bash
curl -F "file=@prices.csv" http://localhost:8000/api/v1/data/import
```
```json
{"run_id": 2, "symbols": 1, "rows_written": 1, "rows_rejected": 0}
```
Full history: `curl -F "file=@../dse_data.csv" http://localhost:8000/api/v1/data/import` (`413` above `MAX_UPLOAD_BYTES`).
`422` if required columns are missing: `{"detail": "missing required columns: ['open', 'high', 'low', 'volume']"}`.

## GET /api/v1/ohlcv/{symbol}?timeframe=D&limit=250&adjusted=true
`timeframe` is `M`, `W`, `D` or `H`; `limit` 1-5000; `adjusted=false` returns prices as traded (see *Adjusted and unadjusted prices*). Returns `{"symbol", "timeframe", "adjusted", "bars": [{"datetime", "open", "high", "low", "close", "volume", "source"}]}`; `404` if no bars.

## GET /api/v1/analysis/{symbol}
Runs the full engine for one share across Monthly, Weekly and Daily (Hourly only if the database holds hourly bars), stores the results in SQLite and returns them.

Query: `timeframe` (chart timeframe, default `D`), `limit` (chart bars, 20-2000, default 250), `capital` (BDT, default 1,000,000, used for position size), `adjusted` (default `true`; `false` shows the chart at traded prices).
```json
{
  "symbol": "DEMOBANK",
  "as_of": "2026-06-11",
  "weights_version": "v1",
  "signal": {
    "action": "Watchlist",
    "score": 55.5,
    "confidence": 39.2,
    "confidence_rule": 39.2,
    "why": [
      "trend strong"
    ],
    "alignment": {
      "M": "neutral",
      "W": "bullish",
      "D": "bullish"
    }
  },
  "plan": {
    "entry": 166.0,
    "stop_loss": 157.65,
    "targets": [
      182.7,
      191.06
    ],
    "position_size": 903,
    "risk_per_share": 8.35,
    "risk_amount_bdt": 10000.0,
    "risk_reward": 2.0,
    "risk_score": 7.6,
    "risk_flags": [
      "size_capped_by_position_limit"
    ]
  },
  "ai": null,
  "per_timeframe": {
    "D": {
      "bias": 0.667,
      "alignment": "bullish",
      "action": "Watchlist",
      "score": 55.5,
      "confidence": 34.2,
      "components": {
        "trend": 70.9,
        "momentum": 54.5,
        "flow": 58.5,
        "volume": 35.3,
        "fib_confluence": 50.0,
        "trading_models": 50.0
      },
      "risk_penalty": 0.0,
      "risk_flags": [],
      "structure": {
        "trend": "range",
        "higher_low": false,
        "higher_high": true,
        "support": 158.44,
        "resistance": 172.11,
        "bos": null,
        "wick_rejection": false,
        "wick_at_support": false
      },
      "fibonacci": {
        "anchor": {
          "low": 158.44,
          "high": 172.11,
          "direction": "down"
        },
        "zone": {
          "kind": "retracement",
          "ratio": 0.5,
          "price": 165.275,
          "distance_pct": 0.437
        },
        "levels": [
          {
            "kind": "retracement",
            "ratio": 0.236,
            "price": 161.67
          },
          "..."
        ]
      },
      "models": [
        {
          "model_name": "fib_pullback_uptrend",
          "timeframe_used": "D",
          "detected_setup": false,
          "bias": "neutral",
          "confidence": 0.0,
          "key_levels": {
            "support": 158.44,
            "zone_price": 165.275
          },
          "rationale_tags": []
        },
        "..."
      ]
    },
    "W": "...",
    "M": "..."
  },
  "chart": {
    "timeframe": "D",
    "candles": {
      "datetime": [
        "2025-06-29",
        "..."
      ],
      "open": [
        165.31,
        "..."
      ],
      "high": [
        "..."
      ],
      "low": [
        "..."
      ],
      "close": [
        "..."
      ],
      "volume": [
        "..."
      ]
    },
    "indicators": {
      "rsi": [
        "..."
      ],
      "macd": [
        "..."
      ],
      "macd_signal": [
        "..."
      ],
      "macd_hist": [
        "..."
      ],
      "mfi": [
        "..."
      ],
      "rel_volume": [
        "..."
      ],
      "ema20": [
        "..."
      ],
      "ema50": [
        "..."
      ]
    },
    "swings": [
      {
        "datetime": "2025-06-30",
        "type": "swing_low",
        "price": 161.75,
        "classification": "HL"
      },
      "..."
    ]
  }
}
```
When the model service is trained and reachable, `ai` is `{"p_success", "p_stop", "base_rate", "model_version", "trusted_success", "trusted_stop"}`. Confidence is adjusted only when `trusted_success` is true (the model passed its out-of-sample gate, see `docs/MODEL_EVALUATION.md`).
Errors: `404` unknown symbol, `422` invalid parameter or too little daily history (`{"detail": "not enough D bars (need 120)"}`).

## GET /api/v1/chart/{symbol}
Data for the interactive chart page: candles, indicator overlays and panels, and the engines' own overlays. Indicators use the same functions as the engines (`dse_core.indicators`, `dse_core.structure`), computed over at least the engines' own window, so EMAs, RSI and MACD match `/analysis`. Fibonacci levels, the market-structure state, today's signal and the risk plan come from one engine run that is not saved (the chart never writes to the database). `404` for an unknown share or one with no bars, `422` for invalid parameters.

| Parameter | Meaning |
|---|---|
| `timeframe` | `D` (default), `W` or `M`. Weekly and Monthly bars are derived from Daily. There is no `H`: the stored DSE data is end-of-day |
| `limit` | Bars to return, newest last (20 to 10000, default 500) |
| `adjusted` | `false`: candles and price overlays at the prices actually traded (see below); RSI, MACD, Fibonacci and the plan stay adjusted |
| `sma`, `ema` | Moving-average periods, repeat for several (`?sma=50&sma=200`); 2 to 400; defaults 50, 200 and 20, 50 |
| `bb_period`, `bb_std` | Bollinger Bands: SMA period (default 20) and width in population standard deviations (default 2, 0.5 to 4) |
| `engine` | `false` skips the engine run: no Fibonacci, structure, current signal or plan (`engine` is `null`) |

`overlays` holds `sma<p>`, `ema<p>`, `bb_upper`, `bb_middle` and `bb_lower`; `panels` holds `volume_ma`, `rsi`, `macd`, `macd_signal` and `macd_hist`; every list lines up with `candles.datetime`, with `null` during warm-up. `swings` are the confirmed pivots in the window. `signals` are the stored Daily signals (`final_signals`, written by `/analysis` and the scans) in the window, each placed on the bar that contains its date (`bar`; the week or month start on `W` and `M`). `engine.fibonacci` is `null` when the timeframe has too few bars for the engines, with the reason in `engine_note`.
`GET /api/v1/chart/GP?limit=20&sma=50&ema=20` (lists shortened):
```json
{"symbol": "GP", "name": null, "sector": "Telecommunication", "category": "A", "timeframe": "D", "adjusted": true, "adjustments": [],
 "bars": 20, "bars_available": 4040, "first_date": "2026-11-18", "last_date": "2026-12-15",
 "candles": {"datetime": ["...", "2026-12-15"], "open": ["...", 233.1], "high": ["...", 234.0], "low": ["...", 232.4],
             "close": ["...", 232.6], "volume": ["...", 50709.0]},
 "overlays": {"sma50": ["...", 232.508], "ema20": ["...", 231.2408],
              "bb_upper": ["...", 236.2438], "bb_middle": ["...", 230.125], "bb_lower": ["...", 224.0062]},
 "panels": {"volume_ma": ["...", 87793.8], "rsi": ["...", 55.4247], "macd": ["...", 0.5472], "macd_signal": ["...", -0.0109],
            "macd_hist": ["...", 0.5581]},
 "params": {"sma": [50], "ema": [20], "bollinger": {"period": 20, "std": 2.0}, "rsi": {"period": 14, "oversold": 30, "overbought": 70},
            "macd": {"fast": 12, "slow": 26, "signal": 9}, "volume_ma": 20, "pivot_window": 5},
 "swings": [{"datetime": "2026-12-02", "type": "swing_high", "price": 236.2, "classification": "HH"}],
 "signals": [{"datetime": "2026-12-15", "bar": "2026-12-15", "action": "Hold", "score": 47.9, "confidence": 2.4,
              "entry": 232.6, "stop_loss": 226.42}],
 "engine": {"signal": {"as_of": "2026-12-15", "action": "Hold", "score": 47.9, "confidence": 2.4, "why": ["flow strong", "..."],
                       "alignment": {"M": "bearish", "W": "bearish", "D": "neutral"}},
            "plan": {"entry": 232.6, "stop_loss": 226.42, "targets": [239.19, 243.0], "risk_reward": 1.07, "risk_score": 37.5, "...": "..."},
            "fibonacci": {"anchor": {"low": 225.2, "high": 236.2, "direction": "up", "low_date": "2026-11-26", "high_date": "2026-12-02"},
                          "zone": {"kind": "retracement", "ratio": 0.382, "price": 231.998, "distance_pct": 0.259},
                          "levels": [{"kind": "retracement", "ratio": 0.236, "price": 233.604}, "..."]},
            "structure": {"trend": "up", "higher_low": true, "higher_high": true, "support": 225.2, "resistance": 236.2, "bos": null,
                          "wick_rejection": false, "wick_at_support": false}},
 "engine_note": null}
```
A call takes about 0.2 s on the full DSE history.

## GET /api/v1/signals?action=Buy
Analyses every share and returns compact signals sorted by score. `action` filter: `Buy|Sell|Hold|Watchlist`. Shares that cannot be analysed are listed in `skipped`.
```json
{"signals": [{"symbol": "DEMOBANK", "sector": "Bank", "as_of": "2026-06-11", "action": "Watchlist", "score": 55.5, "confidence": 39.2,
              "risk_score": 7.6, "entry": 166.0, "stop_loss": 157.65, "targets": [182.7, 191.06],
              "alignment": {"M": "neutral", "W": "bullish", "D": "bullish"}, "ai_trusted": false}],
 "skipped": []}
```
Cost: about 0.15 s of CPU per share (see `docs/SYSTEM_REQUIREMENTS.md`).

## POST /api/v1/portfolio/plan
Ranks `Buy` signals by risk-adjusted quality, allocates capital under position and sector caps, reports constraint alerts.
Body: `capital` (> 0, required), `symbols` (optional list), `max_holdings` (1-50), `max_position_pct` (0-100), `allocation_mode` (`equal` | `confidence_weighted`), `save` (bool), `portfolio_name`.
```json
{"capital": 1000000, "max_holdings": 5, "save": false}
```
```json
{"capital": 1000000.0,
 "allocations": [{"symbol": "DEMOTEXT", "sector": "Textile", "rank": 1, "weight_pct": 15.0, "amount_bdt": 149972.97, "quantity": 3129,
                  "entry": 47.93, "stop_loss": 46.28, "targets": [51.24, 52.89], "risk_score": 7.1, "confidence": 83.2}],
 "cash": 850027.03,
 "alerts": [{"type": "position_cap_binding", "message": "Every position is at the 15% cap; the rest stays in cash."}],
 "risk_summary": {"total_risk_bdt": 5162.85, "total_risk_pct": 0.52, "invested_pct": 15.0},
 "ranked": ["..."], "skipped": [], "signals_evaluated": 6}
```
Alert types: `max_holdings`, `sector_cap`, `position_cap_binding`, `no_candidates`.

## GET /api/v1/portfolio?name=default
Saved plan: `{"portfolio_name": "default", "positions": [{"symbol", "status", "rank", "target_weight", "quantity", "avg_cost"}]}`.

## GET /api/v1/model/info
Latest training report (proxy to the model service): per-target walk-forward metrics for the model and both baselines, per-fold results, failure cases, gate result, `synthetic_share`. `404` if untrained, `503` if the model service is down.

## POST /api/v1/model/train
Retrains on the data currently in the database (takes seconds to a few minutes). Returns the same report as `/model/info`. `422` if there is not enough data.

## GET /api/v1/audit?limit=50
Recent system events (`validation_reject`, `portfolio_saved`, `model_train_requested`, ...).

## GET /api/v1/market/overview?top=10
Market Overview for the newest stored session, built from the stored daily prices of active, tradable shares (indices and bonds excluded). `top` (1-50) sets the rows per list. `404` if no data is loaded.

Lists: `gainers`, `losers` (by change %), `most_traded` (by turnover = close x volume), `most_volume`, `volume_spikes` (volume at least 2x the average of the previous 20 sessions), `at_52w_high` / `at_52w_low` (the session's high or low set the 52-week extreme), and `returns` (best and worst shares over 7, 30, 90 and 365 calendar days, with the median).
```json
{"as_of": "2025-02-26", "previous_date": "2025-02-25", "universe": 415, "traded": 411,
 "breadth": {"advancers": 129, "decliners": 218, "unchanged": 64},
 "turnover_bdt": 4564793111.2, "volume": 212732746.0, "at_52w_high_count": 1, "at_52w_low_count": 2,
 "gainers": [{"symbol": "BPML", "name": null, "sector": "Paper & Printing", "category": "Z", "close": 37.8, "change": 3.4,
              "change_pct": 9.8837, "volume": 403504.0, "turnover_bdt": 15252451.2}, "..."],
 "losers": ["..."], "most_traded": ["..."], "most_volume": ["..."], "volume_spikes": ["..."], "at_52w_high": ["..."], "at_52w_low": ["..."],
 "returns": {"30d": {"best": [{"symbol": "SALAMCRST", "sector": "Engineering", "close": 21.5, "ret_30d": 117.1717}, "..."],
                     "worst": ["..."], "median_pct": 2.8689}, "7d": "...", "90d": "...", "365d": "..."}}
```
Results are cached until the newest session, an adjustment or a stored signal changes, so repeat calls are instant (the first takes about 1.5 s on the full DSE history).

## GET /api/v1/market/sectors
Sector performance for the newest session, plus median returns over longer periods. The sector change is the average of its shares' daily change (also given as median and turnover-weighted); the portal has no free-float market capitalisation, so these are not DSE's official sector indices. Sorted by turnover. `404` if no data is loaded.
```json
{"as_of": "2025-02-26",
 "sectors": [{"sector": "Bank", "symbols": 36, "traded": 36, "advancers": 3, "decliners": 25,
              "avg_change_pct": -1.3141, "median_change_pct": -1.0302, "turnover_weighted_change_pct": -1.2761,
              "turnover_bdt": 705323248.0, "turnover_share_pct": 15.4514,
              "median_ret_7d": 1.0773, "median_ret_30d": 3.4191, "median_ret_90d": 0.2924, "median_ret_365d": -15.1236,
              "top_gainer": "IFIC", "top_loser": "MIDLANDBNK"}, "..."]}
```

## GET /api/v1/market/price-board
The price board: one row per active, tradable share for the newest stored session. `404` if no data is loaded.

| Parameter | Meaning |
|---|---|
| `search` | Part of a code, company name or sector (case-insensitive) |
| `sector`, `category` (`A`, `B`, `N`, `Z`, `SME`) | Repeat to pick several, e.g. `?sector=Bank&sector=Cement` |
| `status` | `all` (default), `gainers`, `losers`, `unchanged` (within ±0.005 %) or `not_traded` (no trade in the newest session) |
| `sort` | `symbol` (default), `close`, `change`, `change_pct`, `open`, `high`, `low`, `volume`, `value_mn`, `trades`, `sector` |
| `order` | `asc` (default) or `desc`; rows with no value for the sort field always come last |

`close` is the last traded price. `value_mn` is DSE's traded value in BDT million where the day-end data carries it, otherwise close x volume; `trades` is empty for bulk-imported history. A `not_traded` share keeps its last `close` and `last_date`, while its session fields are `null`. `breadth` counts the rows left after `search`, `sector` and `category` but before `status`; `totals` add up the rows returned. Invalid values are rejected with `422`.
`GET /api/v1/market/price-board?sort=value_mn&order=desc`:
```json
{"as_of": "2026-12-15", "count": 385,
 "breadth": {"all": 385, "gainers": 167, "losers": 153, "unchanged": 59, "not_traded": 6},
 "totals": {"volume": 364658000.0, "value_mn": 12979.64, "trades": 308161},
 "sectors": ["Bank", "Cement", "..."], "categories": ["A", "B", "Z"],
 "rows": [{"symbol": "MALEKSPIN", "name": null, "sector": "Textile", "category": "A", "last_date": "2026-12-15", "status": "gainers",
           "close": 82.1, "prev_close": 78.4, "change": 3.7, "change_pct": 4.7194, "open": 78.5, "high": 85.6, "low": 78.0,
           "volume": 6095231.0, "value_mn": 503.824, "trades": 4449}, "..."]}
```
Like the Market Overview, it rests on the cached market snapshot: the first call after new data takes a few seconds, later calls are instant.

## POST /api/v1/screener
Filters every active, tradable share. All filters are optional and combine with AND; a share with no value for a filtered field (for example no RSI yet) is left out. Unknown filter names are rejected with `422`.

| Filter | Meaning |
|---|---|
| `sectors`, `categories` (`A`, `B`, `N`, `Z`, `SME`), `signals` (`Buy`, `Sell`, `Hold`, `Watchlist`), `symbols` | Lists to match |
| `price_min`, `price_max`, `change_pct_min`, `change_pct_max` | Last close and last session's change |
| `rsi_min`, `rsi_max` | RSI(14) on daily closes |
| `min_rel_volume` | Volume spike: last session's volume / average of the previous 20 sessions |
| `min_turnover_bdt` | Last session's close x volume |
| `ret_7d_min` ... `ret_365d_max` | Returns over 7, 30 and 365 days (%) |
| `within_pct_of_52w_high`, `within_pct_of_52w_low` | Distance from the 52-week extremes (%) |
| `signal_score_min`, `traded_today` | Last stored signal score; traded in the newest session |

The signal filters use the signals stored in `final_signals` by the scanner or the analysis page; the response has a note when none are stored yet.
```json
// request
{"filters": {"rsi_max": 30, "categories": ["A"]}, "sort_by": "turnover_bdt", "descending": true, "limit": 200}
// response
{"filters": {"rsi_max": 30.0, "categories": ["A"]}, "as_of": "2025-02-26", "universe": 415, "matches": 2, "notes": [],
 "rows": [{"symbol": "WALTONHIL", "sector": "Engineering", "category": "A", "close": 470.2, "change_pct": -0.4868,
           "turnover_bdt": 8530838.6, "rel_volume": 1.5675, "rsi14": 28.8271, "high_52w": 765.0, "low_52w": 428.9,
           "pct_from_52w_high": -38.5359, "ret_30d": -6.6508, "signal": null, "...": "..."}, "..."]}
```
`saved_name` runs a saved screen or a preset instead of `filters` (`404` if unknown). `sort_by` is any numeric column of the rows.

## GET /api/v1/screens
`{"saved": [{"name", "filters", "created_at", "updated_at"}], "presets": [{"name": "Oversold (RSI below 30)", "filters": {"rsi_max": 30}}, ...]}`.

## PUT /api/v1/screens/{name}
Body: the filters object above. Saves or overwrites the named screen in the `saved_screens` table. `DELETE /api/v1/screens/{name}` removes it (`204`, or `404` if unknown).

## GET /api/v1/stats/{symbol}?adjusted=true
Statistics for the stock page: last session, 52-week high and low with their dates, position in the 52-week range, returns over 7, 30, 90 and 365 days and year to date, 30-day average volume and turnover. `404` if the share has no daily bars.
```json
{"symbol": "GP", "sector": "Telecommunication", "category": "A", "adjusted": true, "as_of": "2025-02-25",
 "close": 344.1, "prev_close": 344.9, "change": -0.8, "change_pct": -0.232, "day_range": [342.0, 345.1], "volume": 620471.0,
 "high_52w": 387.0, "high_52w_date": "2024-08-15", "low_52w": 221.0, "low_52w_date": "2024-06-20",
 "pct_from_52w_high": -11.0853, "pct_from_52w_low": 55.7014, "position_in_52w_range_pct": 74.1566,
 "returns_pct": {"7d": 0.0873, "30d": 4.2411, "90d": 7.1629, "365d": 20.0628, "ytd": 6.4995},
 "avg_volume_30d": 328626.68, "avg_turnover_30d_bdt": 112226193.62, "all_time_high": 513.1,
 "first_date": "2009-11-16", "bars": 3614, "adjustments": []}
```

### Adjusted and unadjusted prices
Stored daily bars are back-adjusted for bonus, rights and split events: bars before an ex-date are multiplied by the event's ratio and volume divided by it. `adjusted=false` on `/stats/{symbol}`, `/ohlcv/{symbol}`, `/analysis/{symbol}` and `/chart/{symbol}` undoes the events recorded in `price_adjustments` (detected by the DSE updater), giving the prices actually traded. In `/analysis`, only the chart's candles, EMAs and swing points change (`chart.adjusted`, `chart.adjustments`); indicators, signals, Fibonacci levels and the risk plan always use adjusted prices. History that was already back-adjusted in `dse_data.csv` cannot be undone.

## Watchlists
- `GET /api/v1/watchlist?list_name=default`: `{"list_name", "as_of", "lists": ["default", ...], "items": [{"symbol", "note", "added_at", "close", "change_pct", "rsi14", "rel_volume", "pct_from_52w_high", "ret_30d", "signal", ...}]}`.
- `POST /api/v1/watchlist` with `{"symbol": "GP", "list_name": "default", "note": "dividend"}`: adds the share (`201`, returns the list; `404` for an unknown code).
- `DELETE /api/v1/watchlist/{symbol}?list_name=default`: `204`, or `404` if the share is not on the list.

## Portfolio tracker
A buy/sell journal (`trades` table) with holdings and profit/loss derived from it by the average-cost method: a buy adds price x quantity + fees to the cost; a sell realises price x quantity - fees - average cost x quantity. Trades dated before a recorded bonus or rights issue are restated into today's terms (100 shares at 100 before a 1:1 bonus count as 200 at 50), so the comparison with the latest close stays fair.

- `POST /api/v1/trades` with `{"symbol": "BRACBANK", "side": "buy", "quantity": 1000, "price": 50, "fees": 0, "trade_date": "2025-01-05", "portfolio_name": "default", "note": null}`: `201` with the new `id` and the updated holdings. `422` for a future date or for selling more than is held; `404` for an unknown code.
- `GET /api/v1/trades?portfolio_name=default`: the journal, newest first. `DELETE /api/v1/trades/{id}` removes one trade.
- `GET /api/v1/holdings?portfolio_name=default`:
```json
{"portfolio_name": "default", "portfolios": ["default"],
 "positions": [{"symbol": "BRACBANK", "sector": "Bank", "quantity": 1000.0, "avg_cost": 50.0, "cost_basis": 50000.0,
                "last_close": 52.4, "last_date": "2025-02-26", "market_value": 52400.0, "unrealized_pl": 2400.0,
                "unrealized_pl_pct": 4.8, "day_change": -1000.0, "realized_pl": 0.0, "opened": "2025-01-05", "weight_pct": 100.0}],
 "closed": [],
 "totals": {"cost_basis": 50000.0, "market_value": 52400.0, "unrealized_pl": 2400.0, "unrealized_pl_pct": 4.8,
            "realized_pl": 0.0, "day_change": -1000.0}}
```

## News and company financials
Announcements, financial results and dividends from the public DSE company pages (`www.dse.com.bd/company/{CODE}`) and the market news feed (`www.dse.com.bd/news`), stored in `company_news`, `company_profile`, `company_financials` and `company_dividends`. The backend keeps them current on its own (`NEWS_AUTO_UPDATE`): the feed every 30 minutes Sun-Thu 09:00-18:00 and every 3 hours otherwise, re-reading the page of any share that just published results or a dividend, and every company page daily at 16:30 (pages read in the last 20 hours are skipped). Requests are 1.5 s apart. When DSE cannot be reached the stored data is kept and the error is reported in `/news/status`.

Each item gets a normalised `event_type`: `earnings`, `dividend` (declarations), `corporate_action` (record date, spot, suspension, disbursement), `agm`, `board_meeting`, `rating`, `price_sensitive` (other) or `notice` (routine, such as mutual-fund NAVs). `record_date`, `cash_dividend_pct`, `stock_dividend_pct`, `eps`, `eps_prev` (comparable period) and `nav` are read from the text with simple patterns and are `null` when not written in a recognised form. `sentiment` (-1 to 1) and `sentiment_label` are a transparent keyword score: for results the relative EPS change, for a dividend declaration +0.5 (-0.5 for "no dividend"), routine notices 0, otherwise positive minus negative keywords. It is not a language model.

### GET /api/v1/news
Newest first. Filters: `symbol`, `event_type` (repeat), `since`, `until`, `search` (title, text or code), `sentiment`, `limit` (1-2000, default 200).
```json
{"count": 45, "returned": 1, "sentiment_note": "Sentiment is a simple keyword score (EPS change for results), not a language model.",
 "items": [{"id": "6c1d...", "symbol": "BDCOM", "published_date": "2026-11-12", "published_time": null, "category": "Financials",
            "event_type": "earnings", "title": "Q1 Financials", "body": "(Q1 Un-audited): EPS was Tk. 0.25 for July-September 2026 as against Tk. 0.33 ...",
            "record_date": null, "cash_dividend_pct": null, "stock_dividend_pct": null, "eps": 0.25, "eps_prev": 0.33, "nav": 15.41,
            "sentiment": -0.242, "sentiment_label": "negative", "fetched_at": "2026-12-16 17:33:32"}],
 "event_types": {"earnings": "Earnings (quarterly / annual results)", "...": "..."}}
```

### GET /api/v1/news/status
Counts, freshness, the schedule and the last run of each job (`poll`, `refresh`, `follow_up`, `manual`) with its message and failures: `{"news_items", "news_symbols", "latest_news_date", "companies_read", "companies_failed", "last_company_read_at", "universe", "by_event_type", "failed": [{"symbol", "last_attempt", "message"}], "jobs": {"poll": {"started_at", "finished_at", "status": "ok|partial|failed|running", "message", "details"}}, "running": {...}, "auto_update": true, "schedule": {"poll_minutes": 30, "refresh_at": "16:30", "next_poll", "next_refresh"}}`.

### POST /api/v1/news/refresh
`202`, runs in the background (poll `/news/status`). Body (all optional): `{"symbols": ["BDCOM"], "force": false, "latest_only": false}`. Without `symbols` every active share is read; `force` re-reads pages read in the last 20 hours; `latest_only` reads only the market feed (one request). Returns `{"status": "busy"}` while a job runs.

### GET /api/v1/company/{symbol}/events
The price and volume reaction to each of the share's announcements, from the stored daily bars (adjusted for bonus and rights issues). Day 0 is the first session on or after the publication date, or the next one when the feed timed it at or after the 14:30 close. Abnormal return = the share's daily return minus the market's (the DSEX index, `00DSEX`, or the equal-weighted average of all shares when it is not stored). `car_h` is the cumulative abnormal return over days 0..h-1 in %, `ret_h` the raw return from the close before day 0, `abvol_h` the average volume over days 0..h-1 divided by the average over days -60..-6, `t_h` = CAR / (daily abnormal-return volatility over days -60..-6 x sqrt(h)), `runup` the CAR over days -5..-1. `status` is `ok`, `pending` (no session after it yet) or `too little history before the event`. Parameters: `horizons` (repeat, 1-60, default 1, 3, 5, 10), `event_type` (repeat), `since`. `by_type`, `earnings_by_eps_change` and `by_sentiment` average the reactions per group: `n`, `mean_car`, `median_car`, `pct_positive`, cross-sectional `t_stat`, `significant` (|t| >= 1.96 over at least 5 events) and `mean_abnormal_volume`, per horizon.
```json
{"symbol": "BDCOM", "horizons": [1, 3, 5, 10], "market_proxy": "DSEX index (00DSEX)",
 "method": {"estimation_window": [-60, -6], "runup_days": 5, "close_time": "14:30"}, "counts": {"ok": 45},
 "events": [{"published_date": "2026-10-28", "event_type": "dividend", "title": "Dividend Declaration", "cash_dividend_pct": 10.0,
             "record_date": "2026-11-19", "sentiment_label": "positive", "day0": "2026-10-28", "status": "ok", "price_before": 28.0,
             "runup": 1.2, "sd_daily": 2.1, "car_1": 5.976, "ret_1": 6.1, "abvol_1": 0.9, "t_1": 2.8, "car_5": 7.53, "abvol_5": 0.86, "t_5": 1.76, "...": "..."}],
 "by_type": [{"group": "dividend", "label": "Dividend declaration", "events": 4,
              "horizons": {"5": {"n": 4, "mean_car": 10.616, "median_car": 9.9, "pct_positive": 100.0, "t_stat": 3.1, "significant": false,
                                 "mean_abnormal_volume": 1.4}, "...": "..."}}],
 "earnings_by_eps_change": ["..."], "by_sentiment": ["..."],
 "disclaimer": "Correlation is not causation: ..."}
```
`404` for an unknown share, `422` for a bad horizon or type.

### GET /api/v1/events/study
The same measurement pooled over every share with stored announcements (or the `symbol` codes given, repeat), grouped the same way, plus the ten largest abnormal gains and falls at the longest horizon. Parameters: `horizons`, `event_type` (default: every type except `notice`), `since` (default three years ago). Cached until the news, the prices or the parameters change. Response: `{"since", "horizons", "event_types", "market_proxy", "symbols", "events", "events_measured", "by_type", "earnings_by_eps_change", "by_sentiment", "largest_gains", "largest_falls", "disclaimer"}`.

### GET /api/v1/company/{symbol}/financials
The company profile from its DSE page (name, sector, category, year end, face value, EPS, NAV, P/E, dividend yield, 52-week range, AGM date, DSE's as-of date), the audited figures per year set against our year-end close, dividends, interim results, the shareholding pattern and the results read from announcements. `current` uses our latest stored close: P/E = close / latest audited EPS, P/B = close / NAV per share, dividend yield = last cash dividend % x face value / close. `annual[]` adds `price_fy_end`, `eps_growth_pct`, `price_return_fy_pct` and `price_return_next_12m_pct`; `correlation` gives Pearson r between EPS growth and those price changes (only with 4 or more years; indicative). `freshness` says when the page was last read and whether the last attempt failed. `404` until the company page has been read.
```json
{"symbol": "BDCOM", "profile": {"name": "BDCOM Online Ltd.", "sector": "IT", "category": "A", "year_end": "June", "eps": 0.86, "nav": 15.58,
                                "pe": 38.84, "dividend_yield": 2.12, "as_of": "2026-12-15", "fetched_at": "2026-12-16 17:33:32", "...": "..."},
 "current": {"price": 33.4, "price_date": "2026-12-15", "pe": 38.84, "pb": 2.14, "dividend_yield_pct": 1.5},
 "annual": [{"year": 2025, "fy_end": "2025-06-30", "eps": 0.86, "nav": 15.58, "profit_mn": 51.73, "pe_dse": 27.34, "dividend": "5.00, 5%B",
             "dividend_yield": 2.12, "price_fy_end": 23.6, "eps_growth_pct": -3.4, "price_return_fy_pct": -4.7, "price_return_next_12m_pct": 41.1}],
 "dividends": [{"year": 2025, "cash_pct": 5.0, "stock_pct": 5.0, "yield_pct": 2.12, "rights": null}],
 "results_from_announcements": [{"published_date": "2026-11-12", "title": "Q1 Financials", "eps": 0.25, "eps_prev": 0.33, "nav": 15.41}],
 "correlation": {"eps_growth_vs_fy_return": {"r": 0.86, "n": 7}, "eps_growth_vs_next_12m_return": {"r": -0.12, "n": 7}, "note": "..."},
 "freshness": {"last_attempt": "2026-12-16 17:33:32", "last_success": "2026-12-16 17:33:32", "status": "ok", "message": null},
 "interim": {"periodEnds": {"q1": "202609"}, "rows": ["..."]}, "share_pattern": ["..."], "disclaimer": "..."}
```

## AI fund manager

Optional; needs `LLM_API_KEY`, `LLM_BASE_URL` and `LLM_MODEL` (see [AI_FUND_MANAGER.md](AI_FUND_MANAGER.md)). Running it
costs money with the model provider, so a report is made at most once per data day and saved: while no newer prices have
arrived, the saved report is returned and no model call is made. `POST /run` also needs a cost confirmation, is rate
limited (`FUND_MANAGER_RUNS_PER_HOUR`, `429` when reached) and allows one run at a time. Not investment advice.

### GET /api/v1/fund-manager/status
`{"configured": true, "model": "deepseek-v4.1-flash-1214", "research_model": "deepseek-v4.1-flash-1214", "fallback_models": ["deepseek-v4.1-flash-1214"], "popular_model": {"model": "...", "from_ranking": true, "period": "24h", "checked_at": "...", "last_error": null, ...}, "provider_host": "...",
"running": false, "data_as_of": "2026-12-15", "limits": {"max_steps": 10, "max_cost_usd": 0.6, "max_tokens": 200000, "runs_per_hour": 4},
"auto_run": true, "last_run": {...}, "saved_report": {"id": 6, "as_of": "2026-12-15", "finished_at": "2026-12-15 12:40:11",
"top10_as_of": "2026-12-15", "models_used": "deepseek-v4.1-flash-1214 (7)", "cost_usd": 0.17, ...}, "is_current": true,
"new_data_since_report": false, "refresh_allowed": false, "refresh_reason": "no new market data since the saved report ...",
"estimated_cost_usd": 0.17, "data": {"price_date": "2026-12-15", "top10_as_of": "2026-12-15", "data_key": "2026-12-15|2026-12-15"},
"disclaimer": "..."}` (`finished_at` is UTC)

### GET /api/v1/fund-manager/latest
The saved report to show; never calls the model. `{"run": {...same as /runs/{id}...} | null, "data": {...}, "is_current",
"new_data_since_report", "refresh_allowed", "refresh_reason", "estimated_cost_usd", "disclaimer"}`.

### POST /api/v1/fund-manager/run
Body `{"confirm_cost": true}` (`force` is accepted as an old name for it). `202` with one of:
`{"status": "cached", "run_id": 6}` when the latest price date already has a saved report (any model; no model call,
whatever the body says); `{"status": "confirm_required", "estimated_cost_usd": 0.17}` when there is new data but
`confirm_cost` is not true; `{"status": "started", "run_id": 7}`; `{"status": "busy"}` while a run is going;
`{"status": "no_data"}` before any prices are stored. `429` at the hourly limit, `503` when not configured.

### GET /api/v1/fund-manager/runs?limit=30
Runs newest first: `id, created_at, finished_at, as_of, trigger (user|scheduled), model, status (running|ok|no_candidate|capped|failed),
risk_level, summary, steps, prompt_tokens, completion_tokens, cost_usd, error, data_key, top10_as_of, models_used, symbols[]`.

### GET /api/v1/fund-manager/runs/{id}
One run with `report` (market_view, market_risk, decision, picks, no_candidate_reason, watch_next, summary, checks, disclaimer),
`trace` (tool name, arguments, answer size) and `picks[]`, each with the engine's `entry_price`, `stop_loss`, `target`,
`engine_action`/`engine_score`, the model's `allocation_pct`, `conviction`, `rationale`, `evidence`, `invalidation`, and
`evaluation`: `returns` after 1/5/10 trading days (`ret_pct`, `benchmark_pct`, `excess_pct`), `outcome`
(`target`, `stop`, `neither` within 10 days, or `pending`), `ret_to_date_pct`.

### GET /api/v1/fund-manager/track-record
`{"picks_evaluated": 6, "benchmark": "DSEX index (00DSEX)", "horizons": {"1d": {"n", "hit_rate_pct", "avg_return_pct", "avg_benchmark_pct",
"avg_excess_pct", "beat_benchmark_pct"}, "5d": {...}, "10d": {...}}, "outcomes": {"target_first", "stop_first", "neither_in_10d", "pending",
"target_rate_pct"}, "picks": [...], "disclaimer": "..."}`

## Top 10 ranking
Our own ranking model (see [RANKING_MODEL.md](RANKING_MODEL.md)). After each DSE end-of-day update the backend judges every stored list whose next session has arrived, then ranks the latest session and stores its Top 10 once (`top10_predictions` refuses updates and deletes). With `API_KEY` set, every endpoint below needs the `X-API-Key` header like the rest of the API. Statistical ranking, not investment advice.

### GET /api/v1/ranking/top10?as_of=YYYY-MM-DD
The latest list (or the one made from the prices of `as_of`). `p_beat` / `p_up` are calibrated probabilities that the share beats the market average / rises next session; `reasons` are the features that moved the share's score most (`effect` in units of the day's score spread, `market_pct` its percentile among all shares that day). Once judged, each pick carries `eval_date`, `ret`, `market_ret`, `excess`, `beat`, `up`, `traded`. 404 before the first list.
```json
{"as_of": "2026-12-15", "for_session": "next session", "model_version": "rank-20261216-223000", "evaluated": false, "result": null,
 "model_edge_proven": true,
 "picks": [{"rank": 1, "symbol": "ABC", "sector": "Bank", "close": 12.3, "score": 0.997, "p_beat": 0.61, "p_up": 0.55,
            "high_confidence": true,
            "reasons": [{"feature": "ret_1", "label": "1-day return", "effect": 0.41, "value": -0.034, "market_pct": 4.1}]}],
 "disclaimer": "Statistical ranking for research and decision support, not investment advice. ..."}
```

### GET /api/v1/ranking/previous
The most recent list that has been judged, with `result` = `{eval_date, hit_rate, up_rate, mean_ret, market_ret, excess}`.

### GET /api/v1/ranking/history?since=&limit_days=30
Stored lists with their outcomes, newest first.

### GET /api/v1/ranking/performance?days=250&window=20
Live track record: `hit_rate` (prediction rate: share of picks that beat the market average next session), `up_rate`, `mean_ret`, `mean_market_ret`, `mean_excess`, `days_beating_market`, the backtest's `backtest_hit_rate` and random-pick level `backtest_base_rate`, and `daily` rows with a rolling prediction rate and cumulative returns.

### GET /api/v1/ranking/backtest?backtest_id=
The walk-forward backtest behind the production model (or the one given): `summary` (days, folds, `mean_top_ret`, `mean_market_ret`, `mean_market_vw_ret`, `mean_excess` with `excess_ci95` and `excess_t`, `mean_net_ret` / `mean_net_excess` after `cost_per_side_pct`, `mean_open_entry_ret`, `hit_rate_beat_market` vs `base_rate_beat_market`, `hit_rate_up` vs `base_rate_up`, `precision_top_decile`, `rank_ic_mean` / `rank_ic_t`, `avg_turnover`, cumulative returns, drawdowns, `random_mean` / `random_p05` / `random_p95` / `p_value_vs_random`, DSEX where stored, `significant`, `beats_baselines`), `folds` (what each retrain chose) and `daily` rows.

### GET /api/v1/ranking/backtests, GET /api/v1/ranking/models
Every stored backtest (summary), and every model version with its status (`production`, `retired`, `rejected`), training window, chosen settings, backtest metrics and the promotion `decision`.

### GET /api/v1/ranking/status
Running job and progress, the last `daily` and `train` runs with errors, the production model, the latest list, lists waiting for their next session, the schedule and settings.

### POST /api/v1/ranking/run
Judge pending lists and make the latest session's list now (synchronous, under a minute). Returns `{"evaluate": {...}, "generate": {"status": "ok" | "exists" | "no_model", ...}}`.

### POST /api/v1/ranking/train
Starts the 2-year walk-forward backtest and the fit of a new model in the background (202; about 5 minutes on a PC). The new model replaces the current one only under the promotion rule. Poll `/ranking/status`.

### GET /api/v1/ranking/agent
Compact read-only view of the latest list for tool-using agents: codes, probabilities, top reasons, the backtest's key numbers and the disclaimer. In Python, `app.services.ranking.service.top10_for_agent(conn)` returns the same.

## Model service (internal, port 8001)
`GET /health`, `GET /model-info`, `POST /predict` with `{"features": {"rsi": 55.1, ...}}` (17 named features) returning `{"p_success", "p_stop", "base_rate", "model_version", "trusted_success", "trusted_stop"}`, `POST /train`.
