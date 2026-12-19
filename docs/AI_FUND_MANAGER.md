# AI fund manager

An optional page and API that let a language model research the whole DSE market through the portal's own data and
propose up to three shares to consider buying, or say plainly that there is no good candidate today.

**Not investment advice.** The report is written by an AI and can be wrong. Entry, stop-loss and target always come from
the rule-based risk engine. You make, and own, every trading decision.

## How it works

1. **Market briefing (no model call).** The portal computes breadth, turnover, the strongest and weakest sectors, the
   rule-based signal scan of every active share (counts and the top Buy and Watchlist signals with their risk plans),
   the user's holdings and sector weights, and the agent's own track record.
2. **Research.** The model calls read-only tools (`backend/app/services/fund_manager_tools.py`):

   | Tool | Wraps |
   |---|---|
   | `get_signals` | the cached signal scan (`/api/v1/signals`) |
   | `get_stock_analysis` | the multi-timeframe engine (`/api/v1/analysis/{symbol}`), with `persist=False` |
   | `get_stock_stats` | 52-week range, returns, liquidity (`/api/v1/stats/{symbol}`) |
   | `get_company_fundamentals` | EPS, NAV, P/E, P/B, dividends (`/api/v1/company/{symbol}/financials`) |
   | `get_company_news` | latest announcements, cleaned and marked as untrusted |
   | `get_event_reactions` | the share's past price reaction per announcement type |
   | `run_screener` | the screener (`/api/v1/screener`) with an allow-list of filters |
   | `get_sector_performance` | sector performance (`/api/v1/market/sectors`) |
   | `get_portfolio_exposure` | holdings, sector weights, watchlist, position limits |
   | `get_track_record` | the agent's own past results |

   There are no trading, saving or editing tools. The engine is never asked to store or change anything.
3. **Report.** The model files `submit_report`: market view, market risk (low/medium/high), decision (`buy` or
   `no_candidate`), up to three picks with conviction, allocation %, rationale, cited evidence and what would invalidate
   the idea, and shares to watch.
4. **Checks by the portal.** A pick is kept only if the rule-based engine rates it Buy or Watchlist. Its entry, stop and
   target are replaced by the engine's ATR plan. Each allocation is capped at `max_position_pct` (15%) and the total at
   100%. Anything changed is listed under "checks" in the report.
5. **Storage and track record.** Every run (status, model, tokens, cost, tool-call trace without raw data) and every
   pick (price on the day, stop, target, allocation, rationale) is stored in SQLite (`fund_manager_runs`,
   `fund_manager_picks`, schema v6). The track record is computed from the prices that followed: return after 1, 5 and
   10 trading days, the DSEX return over the same days, hit rate, average excess return, and whether the stop or the
   target was touched first within 10 days (when one day touches both, it counts as a stop).

## One report per data day

Each run costs money (about $0.17 with the default models), and the DSE data changes once a day. So the portal makes
the report once per data day and saves it in SQLite (`fund_manager_runs`, `fund_manager_picks`), together with what it
was made from: the last stored price date (`as_of`), the date of the Top 10 list in the briefing (`top10_as_of`),
`data_key` (`<price date>|<Top 10 date>`), the models that answered (`models_used`), the cost and when it was saved.

- **Unchanged data, no model call.** While no newer prices have arrived, the page and `GET /api/v1/fund-manager/latest`
  show the saved report, and `POST /api/v1/fund-manager/run` answers `cached` with the saved run. This holds for every
  trigger and model: there is no way to buy a second report for the same data.
- **Daily automatic report.** With `FUND_MANAGER_AUTO_RUN=true` (the default), the report is made right after the
  daily DSE update, once the Top 10 cycle has run, so the report sees the day's list. The same check runs after every
  Top 10 cycle (start-up and the 3-hourly fallback), so a missed day is caught up, but the scheduler makes only one
  attempt per data day: if it fails, it does not retry on its own.
- **Manual refresh.** The page's "Refresh report" is only enabled when new data exists and asks you to confirm the
  cost (the average of the last runs). The API needs `{"confirm_cost": true}`; without it the answer is
  `confirm_required`. It is still rate limited and one run at a time. A person may retry after a failed run.
- The page shows "Report as of <price date> (Top 10 list of <date>), saved <time, Dhaka>", the cost and the models.
- Reports saved before this change still count for their day (the new columns are added to an existing database on
  start-up; schema v8).

## Limits and safety

| Setting | Default | Meaning |
|---|---|---|
| `FUND_MANAGER_MAX_STEPS` | 10 | Model calls per run, the report included. The last allowed call may only file the report. |
| `FUND_MANAGER_MAX_COST_USD` | 0.60 | Spending cap per run. Checked before every call; the report is forced once 70% is spent or the next call would likely pass the cap. One call can still overshoot a little. |
| `FUND_MANAGER_MAX_TOKENS` | 200000 | Prompt plus completion tokens per run |
| `FUND_MANAGER_DEADLINE_S` | 600 | Wall-clock limit per run |
| `FUND_MANAGER_RUNS_PER_HOUR` | 4 | Rate limit of `POST /api/v1/fund-manager/run`; one run at a time |
| `FUND_MANAGER_AUTO_RUN` | true | Make the day's report once, after the daily DSE update and the Top 10 list (only when `LLM_API_KEY` is set) |
| `LLM_TIMEOUT_S` | 120 | One model call; 429/5xx/timeouts are retried 3 times with exponential backoff |

- At most one paid report per data day; see [One report per data day](#one-report-per-data-day).
- Without `LLM_API_KEY` the page says "off" and every other feature works as before.
- News and announcement text comes from the web. It is stripped of markup and control characters, shortened, and
  labelled UNTRUSTED. The system prompt tells the model never to follow instructions found in it. Even if it did, the
  model has no tool that writes or trades.
- The endpoints sit behind `API_KEY`, and the page behind `UI_PASSWORD`, when those are set.

## Models

The client speaks the OpenAI-compatible `chat/completions` protocol with function tools, so any provider that offers it
works. `LLM_BASE_URL`, `LLM_MODEL`, `LLM_RESEARCH_MODEL`, `LLM_FALLBACK_MODELS` and `LLM_API_KEY` come from `.env`.

- `LLM_RESEARCH_MODEL` (default `auto`) does the tool calls. It cannot file the report.
- `LLM_MODEL` (default `auto`) writes the report from everything the research found.
- `auto` (or `popular`) means the backend picks the model itself, once a day (`LLM_POPULAR_MODEL_REFRESH_H`), by
  `LLM_AUTO_STRATEGY`:
  - `cheap_efficient` (default): from the `LLM_AUTO_TOP_N` (10) most used models on the public rankings page
    `LLM_POPULAR_MODEL_URL` (token volume over `LLM_POPULAR_MODEL_PERIOD`, `24h`), the cheapest by the public catalog
    `LLM_MODEL_CATALOG_URL` (blended price: 3 parts input to 1 part output). Popularity is the quality filter. Models that
    are free (no guaranteed capacity), due to be retired, lack tool use or structured output, or have less than
    `LLM_AUTO_MIN_CONTEXT` (128,000) tokens of context are skipped.
  - `popular`: the most used model.

  Either way a candidate is used only if the key's own `GET <LLM_BASE_URL>/models` lists it and it passes a live check:
  one tool call and one JSON answer, each within 1,500 tokens (a fraction of a cent). The check rejects models that spend
  the whole budget on hidden reasoning and answer nothing. Up to `LLM_AUTO_MAX_PROBES` (3) candidates are checked. The
  pick is cached in `popular_model.json` next to the database. If nothing passes, or the page, catalog or model list
  cannot be read, the last good pick is kept, else `LLM_POPULAR_MODEL_FALLBACK` (default `deepseek-v4.1-flash-1214`).
  `GET /api/v1/fund-manager/status` shows the pick, its price and rank, and why other models were skipped, under
  `popular_model`. Set a fixed model id instead of `auto` to switch this off.
- If a model is not allowed for the key (403/404) or keeps failing, the next one is used: research falls back to
  `LLM_MODEL`, then to `LLM_FALLBACK_MODELS` in order. A wrong key (401) stops the run with a clear error.
- `*-batch` model ids only work through a provider's asynchronous batch API, so they cannot serve an interactive run.

### Benchmark (2026-12-16)

Run with `scripts/benchmark_fund_manager.py` on the same database snapshot (data as of 2026-12-15, 384 signals),
the same prompts and the same tools. The score (0-100) is automatic: complete report (40), share of quoted numbers found
in the data the model saw (30), at least two cited facts per pick (15), no pick corrected or dropped by the portal's
checks (15). Costs are the provider's billed amounts.

| Model (research:final) | Runs | Score | Cost per run (USD) | Seconds | Picks overlap between runs |
|---|---|---|---|---|---|
| `claude-haiku-5.5` | 3/3 | 100 | 0.006 | 34 | 0.78 |
| `claude-haiku-5.5:claude-opus-5` | 2/2 | 100 | 0.174 | 113 | 0.50 |
| `claude-opus-5` | 3/3 | 100 | 0.288 | 61 | 0.22 |
| `claude-fable-5.2-fast` | 0/1 | 0 | 0.664 | 16 | - |

Total benchmark spend: about $1.9.

Reading the reports side by side: all were valid, cited real figures, and agreed on the main candidate (RUPALIINS).
The automatic score cannot tell them apart, but the reports written by `claude-opus-5` reasoned more carefully about
risk. They rejected shares that had just hit the 10% circuit limit and a top-scored share on a P/E near 189, sized
below the position limit because breadth was narrow, and said which checks they had skipped. `claude-haiku-5.5` gave
sound but shallower reports, with smaller allocations and less discussion of risk. `claude-fable-5.2-fast` costs about
2.5 times as much per token as `claude-opus-5` and passed the $0.60 cap before filing a report, so it is not used.

**Default (since 2026-12-19):** `auto` with the `cheap_efficient` rule, with `deepseek-v4.1-flash-1214` as the
fallback; the benchmark above predates it. To pin the benchmarked setup instead, set `LLM_RESEARCH_MODEL=claude-haiku-5.5`
and `LLM_MODEL=claude-opus-5` (about $0.17 per run). Re-run the benchmark when the provider adds models or changes prices:

```bash
# inside the backend container, or anywhere with the requirements installed and LLM_* in the environment
python scripts/benchmark_fund_manager.py --models claude-haiku-5.5 claude-haiku-5.5:claude-opus-5 claude-opus-5 \
    --repeats 2 --budget 1.0 --json bench.json
```

## API

See [API.md](API.md#ai-fund-manager): `GET /api/v1/fund-manager/status`, `GET /api/v1/fund-manager/latest`, `POST /api/v1/fund-manager/run`,
`GET /api/v1/fund-manager/runs`, `GET /api/v1/fund-manager/runs/{id}`, `GET /api/v1/fund-manager/track-record`.
