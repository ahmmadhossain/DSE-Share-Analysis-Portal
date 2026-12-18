# DSE Share Analysis Portal

[![CI](https://github.com/ahmmadhossain/DSE-Share-Analysis-Portal/actions/workflows/ci.yml/badge.svg)](https://github.com/ahmmadhossain/DSE-Share-Analysis-Portal/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![FastAPI](https://img.shields.io/badge/API-FastAPI-009688)
![Streamlit](https://img.shields.io/badge/UI-Streamlit-FF4B4B)
![SQLite](https://img.shields.io/badge/DB-SQLite-003B57)
![Docker](https://img.shields.io/badge/deploy-Docker-2496ED)

Multi-timeframe technical analysis, explainable trading signals, risk plans and portfolio allocation for shares on
the **Dhaka Stock Exchange (DSE)**, with an AI model that may only influence a signal after it beats its baselines
out-of-sample.

**Live app: <http://129.221.203.183:8501>** (Oracle Cloud, Singapore) · বাংলা: [README_BN.md](README_BN.md)

> Decision support only, not investment advice.

---

## Contents

- [Why](#why)
- [Features](#features)
- [Architecture](#architecture)
- [Data](#data)
- [Quick start](#quick-start)
- [Deployment](#deployment)
- [Configuration](#configuration)
- [Testing and CI/CD](#testing-and-cicd)
- [AI model and evaluation](#ai-model-and-evaluation)
- [Project layout](#project-layout)
- [Design decisions](#design-decisions)
- [Limitations](#limitations)
- [Documentation](#documentation)

## Why

Retail investors on the DSE usually judge a share from one daily chart. There is no simple, systematic way to combine
the long-term trend (Monthly, Weekly) with timing (Daily), to size a position by risk, or to know how far to trust a
signal. The result is oversized positions, arbitrary stops and ignored higher-timeframe conflicts.

This portal gives individual investors and trading students a transparent second opinion: every signal comes with
the reasons behind it, a stop-loss, targets and a position size.

## Features

| Area | What it does |
|---|---|
| **Real DSE data** | Imports the historical `dse_data.csv` (464 codes, 2000 → Feb 2025, 1.38 M rows) and keeps it current to today from www.dse.com.bd, automatically every trading day |
| **Multi-timeframe** | Weekly and Monthly bars derived from Daily; alignment across timeframes can downgrade or boost a signal |
| **Indicator engine** | RSI, MACD, Money Flow Index, ATR, volume analytics |
| **Market structure** | Swing highs/lows, HH/HL/LH/LL, wick rejection, break of structure |
| **Fibonacci engine** | Retracement and extension levels from structure anchors, with confluence detection |
| **Trading models** | Fibonacci pullback, higher-low reversal and breakout setups in one output format |
| **Signal engine** | Weighted score minus risk penalty → Buy / Sell / Hold / Watchlist, with explanation tags |
| **Risk engine** | Structural stop-loss, targets, position size from risk per trade, risk score and flags |
| **Portfolio engine** | Ranks signals and allocates capital under position and sector caps, with alerts |
| **AI layer** | Calibrated probability of success and of hitting the stop, gated by walk-forward evaluation |
| **Persistence** | Raw OHLCV, indicators, model outputs, signals and an audit log in SQLite |
| **UI** | Branded as **DSE Insight Pro** (own logo and favicon; not affiliated with Dhaka Stock Exchange). A market dashboard home (DSEX/DS30/DSES with sparklines, breadth, top gainers and losers, sector heatmap, latest news), a DSEX/DS30 ticker strip on every page, pages grouped into Market, Analysis, My Portfolio, AI and Admin, light and dark themes with market green and red, a layout that works on phones, and an English/Bengali switch for the navigation and dashboard |
| **Market overview** | Top gainers and losers, most traded, volume spikes, advance/decline breadth, new 52-week highs/lows and 7/30/90/365-day returns for the latest session |
| **Price board** | Every active share's last session in one table: LTP, change and change %, open/high/low, volume, value and trades; search, sector and category (A/B/N/Z/SME) filters, a gainers/losers/unchanged/not-traded switch with counts, sortable columns, colour-coded changes, a per-sector view and optional auto-refresh |
| **Sector performance** | Heatmap of every sector (tile size = turnover, colour = change %), breadth, and median returns by period |
| **Screener** | Filter all shares by price, change, RSI, volume spike, 52-week position, sector, category and signal; save filters by name; ready-made presets |
| **Interactive chart** | Candlestick chart per share with zoom, pan, crosshair and tooltips; Daily / Weekly / Monthly; SMA, EMA and Bollinger overlays; volume, RSI and MACD panels; the engines' swing points (HH/HL/LH/LL), Fibonacci levels, stored signal history and today's signal with stop and targets; Adjusted / Unadjusted; type-to-search shares and a shareable `?symbol=` link; horizontal lines, a trendline and the toolbar's sketch tools |
| **Stock page** | 52-week high/low and position in the range, 7-day to 1-year and YTD returns, 30-day liquidity; Adjusted / Unadjusted price toggle |
| **News & financials** | Company announcements, results, dividends and record dates from the public DSE company pages, kept current automatically; each announcement marked on the share's price chart; the price and volume reaction to every announcement (abnormal return against the DSEX over 1/3/5/10 trading days, abnormal volume, run-up) and an event study per announcement type for one share and for the whole market; EPS, NAV, P/E, P/B and dividend yield over the years against the year-end price; a simple keyword sentiment tag, labelled as such |
| **AI fund manager** (optional) | A language model researches the whole market through the portal's read-only tools (signals, risk plans, sectors, screener, company news and financials, your holdings) and proposes up to three shares with allocation, cited evidence and what would invalidate each idea, or says there is no good candidate today. Stop and target come from the risk engine; picks the engine does not rate Buy or Watchlist are dropped. Every recommendation is stored and measured against the prices that followed (1/5/10-day return vs DSEX, stop or target first). Made once per data day (automatically after the DSE update) and saved; shown again with no model call until new prices arrive. Spending cap per run, rate limit, cost confirmation for a manual refresh. Needs an LLM API key; see [docs/AI_FUND_MANAGER.md](docs/AI_FUND_MANAGER.md) |
| **Top 10 ranking** | Our own ranking model orders every eligible share each evening by its expected next-session return against the market; the list is stored unchanged with probabilities and reasons, judged automatically on the next close, and shown with its live prediction rate, a 2-year walk-forward backtest against the market average and random picks, and every model version with the reason it was promoted or rejected ([details](docs/RANKING_MODEL.md)) |
| **Watchlist and portfolio tracker** | Named watchlists with the latest price, RSI and signal; a buy/sell journal with average cost and unrealised/realised profit and loss, adjusted for bonus and rights issues |

## Architecture

```
                ┌──────────────────────────── Docker ─────────────────────────────┐
  Browser ────► │  Streamlit UI :8501  ──►  FastAPI backend :8000  ──►  Model service │
                │                               │                         │        │
                │                               └──► SQLite (dse.db) ◄────┘        │
                └──────────────────────────────────────────────────────────────────┘
  core/dse_core: pure domain logic + database layer, shared by backend and model service
```

- **Frontend (Streamlit):** analysis chart, signal scanner, portfolio planner, data import and model report, with
  loading states and readable error messages.
- **Backend (FastAPI):** a thin HTTP layer (validation, status codes, request-id logging) over a service layer. The
  engines are pure functions on DataFrames.
- **Model service:** serves calibrated probabilities. If it is down, untrained or not trusted, the app falls back to
  the rule-based confidence.
- **Two run modes:** in development each service runs in its own container (`docker-compose.yml`). In production one
  container runs the UI and the backend with the model service embedded (`Dockerfile`, `docker-compose.oracle.yml`).

**One analysis, end to end:** bars from SQLite → Weekly/Monthly → indicators → structure → Fibonacci → trading models
→ score per timeframe → alignment → risk plan → optional AI adjustment → persisted → JSON.

## Data

| Step | What happens | Code |
|---|---|---|
| Historical import | `dse_data.csv` is cleaned (bad, zero-volume and inconsistent bars dropped or repaired) and bulk-loaded in chunks on first start. `.csv`, `.zip` and `.csv.gz` are accepted | `backend/app/services/dse_csv.py` |
| Instrument metadata | Sector, category (A/B/N/Z) and asset type per code. Indices, bonds and debentures are stored but never scanned | `core/dse_core/instruments.py` |
| Daily update | Fetches every trading day since the last stored day from the DSE Day End Archive, with paging, rate limiting and retries. Idempotent upserts | `services/dse_archive.py`, `services/updater.py` |
| DSEX and DS30 | The same run fetches the DSEX and DS30 closing values from the DSE Market Summary archive (from 18 Dec 2024) and merges them into the history from `dse_data.csv` as `00DSEX` and `00DS30`: missing days are added, days from the file are never overwritten | `updater.update_indices` |
| Corporate actions | When DSE's "yesterday close" differs from the stored close by more than 2 %, earlier bars are back-adjusted once and the adjustment is recorded | `updater.store_rows` |
| Scheduling | At start-up if behind, then daily at 15:30 Asia/Dhaka. Also from the UI (**Refresh DSE data**) or `scripts/update_dse_data.py` | `services/scheduler.py` |
| Company news and financials | The public pages `www.dse.com.bd/company/{CODE}` (snapshot, about two years of announcements, dividend history, audited yearly figures, interim results) and `www.dse.com.bd/news` (the 50 newest disclosures of the market) embed their data in the HTML, so one request per share is enough. robots.txt allows both. Requests are 1.5 s apart, gzip-compressed and retried only on transient errors | `services/dse_company.py` |
| News schedule | The news feed every 30 minutes Sun-Thu 09:00-18:00 (every 3 hours otherwise), re-reading the page of any share that just published results or a dividend; every company page daily at 16:30 and at start-up, skipping pages read in the last 20 hours. Idempotent upserts; when the site is unreachable the stored data stays and the error is shown on the page and at `GET /api/v1/news/status` | `services/company_data.py`, `services/scheduler.py` |

## Quick start

Requires Docker with Compose v2.

```bash
git clone https://github.com/ahmmadhossain/DSE-Share-Analysis-Portal.git
cd DSE-Share-Analysis-Portal
docker compose up --build
```

- UI: <http://localhost:8501> · API docs: <http://localhost:8000/docs>
- Put `dse_data.csv` next to the repository folder (or set `DSE_CSV_HOST_PATH` in `.env`) and it is imported on
  first start. Without it the portal starts empty and fetches recent trading days from DSE; the full file can also be
  uploaded later on the **Data** page.
- After the data is loaded, press **Retrain** on the **Model** page once.

Running without Docker, the Makefile targets and the code map are in [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md).

## Deployment

Production runs on an **Oracle Cloud Always Free** VM in Singapore as a single container
(`docker-compose.oracle.yml`) on port 8501. The SQLite database lives on the VM's disk and the container restarts on
its own after a crash or a reboot. The image builds for both `linux/amd64` and `linux/arm64` (Ampere A1).

On a fresh Ubuntu VM, after opening TCP 8501 in the VCN security list:

```bash
curl -fsSL https://raw.githubusercontent.com/ahmmadhossain/DSE-Share-Analysis-Portal/main/deploy/install-oracle.sh | bash
```

The installer sets up Docker, opens the VM firewall, clones the repository, imports `dse_data.zip` if present and
starts the portal. Full step-by-step guide: [docs/ORACLE_DEPLOY.md](docs/ORACLE_DEPLOY.md)
(বাংলা: [docs/ORACLE_DEPLOY_BN.md](docs/ORACLE_DEPLOY_BN.md)).

After CI passes on `main`, `.github/workflows/deploy.yml` can pull and rebuild on the VM automatically.

## Configuration

All settings are environment variables (see `.env.example`); no secrets are required. The only secret the portal can use is the optional `LLM_API_KEY` of the AI fund manager: keep it in the git-ignored `.env` only.

| Variable | Default | Purpose |
|---|---|---|
| `FRONTEND_PORT` | `8501` | Port of the UI on the host |
| `PORTAL_NAME` | `DSE Insight Pro` | Name shown in the browser tab and on the sign-in page |
| `DSE_CSV_HOST_PATH` | `../dse_data.csv` | Historical file for the development stack |
| `DSE_SEED_FILE` | `dse_data.zip` | Historical file inside `./data` for the production container |
| `DSE_CSV_URL` | (empty) | https link to the historical file, imported when the database is empty |
| `AUTO_UPDATE` | `true` | Daily update from www.dse.com.bd |
| `AUTO_UPDATE_TIME` | `15:30` | Time of the daily update (Asia/Dhaka; the market closes at 14:30) |
| `NEWS_AUTO_UPDATE` | same as `AUTO_UPDATE` | Keep company news and financials current from the DSE company pages |
| `NEWS_POLL_MINUTES` | `30` | How often the DSE news feed is checked in market hours |
| `NEWS_REFRESH_TIME` | `16:30` | Daily pass over every company page (Asia/Dhaka) |
| `NEWS_SYMBOLS` | (empty) | Comma-separated codes to follow; empty means every active share |
| `NEWS_REQUEST_GAP_S` | `1.5` | Seconds between two requests to www.dse.com.bd |
| `RANK_AUTO` | same as `AUTO_UPDATE` | Make the Top 10 list after each DSE update, judge the previous one, retrain weekly |
| `RANK_RETRAIN_DAYS` | `7` | Re-run the walk-forward backtest and retrain when the ranking model is this many days old |
| `RANK_COST_PER_SIDE_PCT` | `0.40` | Trading cost per buy or sell assumed in the ranking backtest |
| `RANK_EXCLUDE_CATEGORIES` | `Z` | DSE categories never put in the Top 10 (comma-separated) |
| `TRAIN_MAX_BARS` | `1500` | Daily bars per share used to train the AI model (use `500` on a 1 GB host) |
| `DEFAULT_CAPITAL` | `1000000` | Default capital (BDT) for the portfolio planner |
| `MAX_UPLOAD_BYTES` | `300000000` | Largest file accepted by the upload endpoint |
| `LOG_LEVEL` | `INFO` | Log level of all services |
| `LLM_API_KEY` | (empty: off) | Secret key of an OpenAI-compatible model provider, for the AI fund manager |
| `LLM_BASE_URL` | (empty) | The provider's `https://.../v1` address |
| `LLM_MODEL` | `claude-opus-5` | Model that writes the fund manager's report |
| `LLM_RESEARCH_MODEL` | `claude-haiku-5.5` | Cheaper model for the research steps (empty: `LLM_MODEL` does everything) |
| `LLM_FALLBACK_MODELS` | (empty) | Models tried in order when one is not allowed for the key or keeps failing |
| `FUND_MANAGER_MAX_COST_USD` | `0.60` | Spending cap per run (also `FUND_MANAGER_MAX_STEPS`, `_MAX_TOKENS`, `_DEADLINE_S`) |
| `FUND_MANAGER_RUNS_PER_HOUR` | `4` | Rate limit of the run endpoint |
| `FUND_MANAGER_AUTO_RUN` | `true` | Make the day's AI report once after the scheduled update (needs `LLM_API_KEY`); reused until new data |

## Testing and CI/CD

```bash
pip install -r requirements-dev.txt -r frontend/requirements.txt
pytest -q                              # domain logic, no-look-ahead causality, ML pipeline, services, API contract
ruff check . && ruff format --check .
```

| Workflow | Runs | Steps |
|---|---|---|
| `ci.yml` | every push and pull request | lint and format check → tests → boot the development stack and the production image with sample data → API and UI smoke tests |
| `deploy.yml` | after CI succeeds on `main` | SSH to the Oracle VM → pull → rebuild → check the live URL |

## AI model and evaluation

A gradient-boosting classifier (scikit-learn `HistGradientBoostingClassifier`) predicts whether price reaches +2 ATR
before −1 ATR within 10 trading days (`success`), and the chance the stop is hit first (`stop_hit`). Training uses
17 causal features, chronological walk-forward folds with a purge gap, Platt calibration and two baselines (constant
base rate and the rule score).

**Trust gate:** the model may change a signal only if its out-of-sample AUC is at least 0.55 **and** its Brier score
beats the constant baseline.

| Target | AUC (model / rule score) | Brier (model / constant) | Gate |
|---|---|---|---|
| `stop_hit` | 0.614 / 0.565 | 0.232 / 0.254 | passes: may adjust risk |
| `success` | 0.553 / 0.520 | 0.1909 / 0.1906 | fails: shown for information only |

Measured on 413 active shares, 539,549 rows (2014-06 → 2025-02). The numbers move as new days arrive; the Model page
always shows the current report. Details, failure cases and caveats: [docs/MODEL_EVALUATION.md](docs/MODEL_EVALUATION.md).

### Top 10 ranking model

A separate model of our own ranks every eligible share each evening by its expected next-session return against the
market (ridge, gradient boosting and their ensemble on 66 causal features), with model choice made on past data only
and a strict 2-year walk-forward backtest. Out of sample, **54.1%** of the picks beat the market average next session
(43.9% for a random eligible share), **+0.36% a day** on average, which is statistically significant. Most of that
edge is between the close and the next open, though: bought at the next open the picks returned −0.09% a day, and
trading the list daily loses to the market after 0.40% costs per side. It is a ranking and watchlist, not a trading
strategy. A retrained model goes live only if it beats the baselines and the current model out of sample. Details:
[docs/RANKING_MODEL.md](docs/RANKING_MODEL.md).

## Project layout

```
├── core/dse_core/          Domain engines (indicators, structure, fibonacci, trading_models, scoring,
│                           risk, portfolio, engine, features, labels) and the SQLite layer (db/)
├── backend/app/            FastAPI app: routers/ (HTTP) and services/ (analysis, data, updater, scheduler,
│                           ranking/ = the Top 10 ranking model)
├── model_service/          Model training, evaluation and prediction API
├── frontend/               Streamlit UI: app.py (navigation shell), pages/, brand.py + static/ (name, logo,
│                           CSS), i18n.py (English/Bengali), charts.py, api.py
├── tests/                  pytest suite and a real-data fixture
├── scripts/                Import / update command-line tools, Windows helpers
├── deploy/                 Production entrypoint and the Oracle Cloud installer
├── loadtest/               Load-test script
├── docs/                   API, deployment, development, model evaluation, system requirements
├── Dockerfile              Production image (single container)
├── docker-compose.yml      Development stack (three services)
└── docker-compose.oracle.yml  Production deployment
```

## Design decisions

| Proposal | Implementation | Reason |
|---|---|---|
| Scrapers for DSE and other market websites | `dse_data.csv` plus the official DSE Day End Archive (JSON), CSV/ZIP import, optional StockChartBD API | dse.com.bd is the primary source and returns clean JSON; the other sites were not needed |
| Hourly timeframe | Engines support `H`; no hourly source yet | No verified hourly DSE data source; the UI explains when it is unavailable |
| XGBoost / LightGBM | scikit-learn `HistGradientBoostingClassifier` (signals) and `HistGradientBoostingRegressor` (Top 10 ranking) | Same model family without an extra native dependency (LightGBM's wheel needs the OpenMP runtime in the image) |
| Corporate-action adjustment | Detected from DSE's "yesterday close" reset | Cash dividends are not adjusted, because DSE does not reset the close for them |

## Limitations

- Single user, no authentication.
- The chart page has no intraday view (the data is end-of-day). Lines sketched with the chart toolbar are not saved;
  the horizontal lines and trendline set on the page last for the browser session only.
- The first full-market scan after new data takes about 1.5 minutes (~0.2 s per share); results are cached until a
  share's data changes, and the scheduler warms the cache after each update.
- The DSE archive endpoint is the website's internal API. If DSE changes it, the updater fails visibly (sidebar,
  logs, `ingest_runs`) and `dse_archive.py` needs adjusting.
- News & Financials: the event study measures association only, not cause; the market-adjusted model assumes a beta of 1,
  and a share with only a few announcements gives noisy averages. Facts such as record dates, dividend percentages and
  EPS are read from the announcement text with simple patterns and can be missed when DSE words them differently. The
  sentiment tag is a keyword count (EPS change for results), not a language model. DSE pages hold about two years of
  announcements per company, so older history is not available.
- Top 10 ranking: the list is judged on the next session's close, but it is made after the close, so the first price you
  can actually buy at is the next open, and most of the predicted move happens overnight. The backtest reports the
  next-open result and the result after trading costs next to the close-to-close one; see [docs/RANKING_MODEL.md](docs/RANKING_MODEL.md).
- Trading models are simple, transparent setups, not validated strategies. Transaction costs, circuit breakers and
  settlement rules are not modelled, and "Sell" means avoid or exit (no retail short selling).

## Future work

The market tools above use only the portal's own DSE daily data. Not built yet:

- Intraday (1-minute, hourly) charts and market depth: these need a licensed real-time DSE feed.
- News summaries with AI (the News & Financials page uses a transparent keyword sentiment tag instead).
- Using news and fundamentals as inputs to the signal engine and the AI model (they are shown beside the signal today, not scored).
- A chart replay mode for practice.
- User accounts, so that watchlists, saved screens and portfolios belong to individual users.

## Documentation

| Document | Contents |
|---|---|
| [docs/API.md](docs/API.md) | REST API reference with real example responses |
| [docs/ORACLE_DEPLOY.md](docs/ORACLE_DEPLOY.md) | Production deployment on Oracle Cloud ([বাংলা](docs/ORACLE_DEPLOY_BN.md)) |
| [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) | Local setup, tests, code map, CI/CD |
| [docs/MODEL_EVALUATION.md](docs/MODEL_EVALUATION.md) | Model method, results, failure cases |
| [docs/AI_FUND_MANAGER.md](docs/AI_FUND_MANAGER.md) | AI fund manager: tools, checks, limits, track record and the model benchmark |
| [docs/RANKING_MODEL.md](docs/RANKING_MODEL.md) | Top 10 ranking model: features, walk-forward backtest, upgrade rule, honest results |
| [docs/SYSTEM_REQUIREMENTS.md](docs/SYSTEM_REQUIREMENTS.md) | Resource estimates and load test |
| [SECURITY.md](SECURITY.md) | Security review, checklist, hardening steps and how to report a problem |
| [ai_usage.md](ai_usage.md) | Disclosure of AI assistance |

## Disclaimer

This software is for education and decision support. It is not investment advice. Market data belongs to its
providers; check the Dhaka Stock Exchange's terms before republishing it.
