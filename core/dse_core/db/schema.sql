-- DSE Signal Portal : SQLite schema v1
-- Principles: raw data (ohlcv) is separate from every computed table.
-- Computed tables can be dropped and rebuilt from ohlcv + config at any time.
-- Timeframe codes: M = Monthly, W = Weekly, D = Daily, H = Hourly.
-- Datetimes are ISO-8601 text in Asia/Dhaka local time (YYYY-MM-DD or YYYY-MM-DD HH:MM:SS).

-- ---------------------------------------------------------------- reference
CREATE TABLE IF NOT EXISTS tickers (
    symbol        TEXT PRIMARY KEY,
    name          TEXT,
    sector        TEXT,
    industry      TEXT,
    category      TEXT,                 -- DSE category: A, B, N, Z
    is_active     INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0,1)),
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

-- --------------------------------------------------------------- raw market data
CREATE TABLE IF NOT EXISTS ohlcv (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol      TEXT NOT NULL REFERENCES tickers(symbol) ON UPDATE CASCADE,
    timeframe   TEXT NOT NULL CHECK (timeframe IN ('M','W','D','H')),
    datetime    TEXT NOT NULL,
    open        REAL NOT NULL,
    high        REAL NOT NULL,
    low         REAL NOT NULL,
    close       REAL NOT NULL,
    volume      REAL NOT NULL CHECK (volume >= 0),
    value       REAL,                   -- traded value (BDT mn) where source provides it
    trades      INTEGER,
    source      TEXT NOT NULL,          -- provider tag: firstapi | dse | lankabd | synthetic
    fetched_at  TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (symbol, timeframe, datetime),
    CHECK (open > 0 AND high > 0 AND low > 0 AND close > 0),
    CHECK (high >= low),
    CHECK (high >= open AND high >= close),
    CHECK (low  <= open AND low  <= close)
);
-- (symbol, timeframe, datetime) lookups use the UNIQUE constraint's index; see init_db for the date index.

-- --------------------------------------------------------------- indicator engine
CREATE TABLE IF NOT EXISTS indicator_rsi (
    symbol TEXT NOT NULL, timeframe TEXT NOT NULL, datetime TEXT NOT NULL,
    period INTEGER NOT NULL DEFAULT 14,
    rsi REAL, rsi_slope REAL,
    zone TEXT CHECK (zone IN ('oversold','neutral','overbought')),
    computed_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (symbol, timeframe, datetime, period),
    FOREIGN KEY (symbol, timeframe, datetime) REFERENCES ohlcv (symbol, timeframe, datetime) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS indicator_macd (
    symbol TEXT NOT NULL, timeframe TEXT NOT NULL, datetime TEXT NOT NULL,
    fast INTEGER NOT NULL DEFAULT 12, slow INTEGER NOT NULL DEFAULT 26, signal_period INTEGER NOT NULL DEFAULT 9,
    macd REAL, signal REAL, histogram REAL,
    cross_event TEXT CHECK (cross_event IN ('bullish','bearish')),
    zero_regime TEXT CHECK (zero_regime IN ('above','below')),
    computed_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (symbol, timeframe, datetime, fast, slow, signal_period),
    FOREIGN KEY (symbol, timeframe, datetime) REFERENCES ohlcv (symbol, timeframe, datetime) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS indicator_money_flow (
    symbol TEXT NOT NULL, timeframe TEXT NOT NULL, datetime TEXT NOT NULL,
    period INTEGER NOT NULL DEFAULT 14,
    mfi REAL,
    flow_state TEXT CHECK (flow_state IN ('inflow','outflow','neutral')),
    computed_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (symbol, timeframe, datetime, period),
    FOREIGN KEY (symbol, timeframe, datetime) REFERENCES ohlcv (symbol, timeframe, datetime) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS indicator_volume (
    symbol TEXT NOT NULL, timeframe TEXT NOT NULL, datetime TEXT NOT NULL,
    ma_period INTEGER NOT NULL DEFAULT 20,
    volume_ma REAL, relative_volume REAL,
    confirmation_flag INTEGER CHECK (confirmation_flag IN (0,1)),
    divergence_flag   TEXT CHECK (divergence_flag IN ('bullish','bearish')),
    computed_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (symbol, timeframe, datetime, ma_period),
    FOREIGN KEY (symbol, timeframe, datetime) REFERENCES ohlcv (symbol, timeframe, datetime) ON DELETE CASCADE
);

-- --------------------------------------------------------------- market structure engine
CREATE TABLE IF NOT EXISTS market_structure (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL REFERENCES tickers(symbol) ON UPDATE CASCADE,
    timeframe TEXT NOT NULL CHECK (timeframe IN ('M','W','D','H')),
    datetime TEXT NOT NULL,                      -- bar at which the pivot sits
    swing_type TEXT NOT NULL CHECK (swing_type IN ('swing_low','swing_high')),
    price REAL NOT NULL,
    classification TEXT CHECK (classification IN ('HL','LL','HH','LH')),
    wick_rejection INTEGER NOT NULL DEFAULT 0 CHECK (wick_rejection IN (0,1)),
    bos_event TEXT CHECK (bos_event IN ('bullish','bearish')),   -- break of structure
    retest_zone_low REAL, retest_zone_high REAL,
    key_levels_json TEXT,
    pivot_window INTEGER NOT NULL DEFAULT 5,     -- bars each side used to confirm the pivot
    computed_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (symbol, timeframe, datetime, swing_type, pivot_window)
);

-- --------------------------------------------------------------- fibonacci engine
CREATE TABLE IF NOT EXISTS fibonacci_levels (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL REFERENCES tickers(symbol) ON UPDATE CASCADE,
    timeframe TEXT NOT NULL CHECK (timeframe IN ('M','W','D','H')),
    anchor_low_dt TEXT NOT NULL, anchor_low REAL NOT NULL,
    anchor_high_dt TEXT NOT NULL, anchor_high REAL NOT NULL,
    anchor_source TEXT NOT NULL DEFAULT 'market_structure' CHECK (anchor_source IN ('market_structure','manual')),
    direction TEXT NOT NULL CHECK (direction IN ('up','down')),
    kind TEXT NOT NULL CHECK (kind IN ('retracement','extension')),
    ratio REAL NOT NULL,                         -- 0.236 ... 1.618
    price REAL NOT NULL,
    confluence_json TEXT,                        -- RSI/MACD/MFI/volume alignment at this zone
    computed_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (symbol, timeframe, anchor_low_dt, anchor_high_dt, kind, ratio)
);

-- --------------------------------------------------------------- trading models / modern model
CREATE TABLE IF NOT EXISTS trading_model_signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL REFERENCES tickers(symbol) ON UPDATE CASCADE,
    model_name TEXT NOT NULL,
    timeframe_used TEXT NOT NULL CHECK (timeframe_used IN ('M','W','D','H')),
    datetime TEXT NOT NULL,
    detected_setup INTEGER NOT NULL CHECK (detected_setup IN (0,1)),
    bias TEXT NOT NULL CHECK (bias IN ('bullish','bearish','neutral')),
    key_levels_json TEXT,
    confidence REAL NOT NULL CHECK (confidence BETWEEN 0 AND 100),
    rationale_tags TEXT,                         -- JSON list
    computed_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (symbol, model_name, timeframe_used, datetime)
);

CREATE TABLE IF NOT EXISTS modern_model_outputs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL REFERENCES tickers(symbol) ON UPDATE CASCADE,
    timeframe TEXT NOT NULL CHECK (timeframe IN ('M','W','D','H')),
    datetime TEXT NOT NULL,
    trend_score REAL, momentum_score REAL, flow_score REAL, volume_score REAL,
    fib_confluence_score REAL, model_score REAL, risk_penalty REAL,
    final_score REAL NOT NULL,
    action_classification TEXT NOT NULL CHECK (action_classification IN ('Buy','Sell','Hold','Watchlist')),
    confidence REAL CHECK (confidence BETWEEN 0 AND 100),
    explanation_tags TEXT,                       -- JSON list
    weights_version TEXT NOT NULL,               -- which config weights produced this row
    computed_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (symbol, timeframe, datetime, weights_version)
);

-- --------------------------------------------------------------- signal + risk output
CREATE TABLE IF NOT EXISTS final_signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL REFERENCES tickers(symbol) ON UPDATE CASCADE,
    datetime TEXT NOT NULL,
    context_timeframe TEXT NOT NULL CHECK (context_timeframe IN ('M','W','D','H')),
    action TEXT NOT NULL CHECK (action IN ('Buy','Sell','Hold','Watchlist')),
    score REAL NOT NULL,
    confidence_rule REAL,                        -- rule-based confidence (0-100)
    confidence REAL,                             -- final confidence after AI adjustment (0-100)
    ai_p_success REAL,                           -- calibrated P(+2 ATR before -1 ATR within 10 bars); NULL if model unavailable
    ai_p_stop REAL,                              -- calibrated P(stop hit within 10 bars)
    alignment_json TEXT,                         -- per-timeframe bias summary M/W/D/H
    entry_price REAL, stop_loss REAL, targets_json TEXT,
    position_size INTEGER, risk_reward REAL,
    risk_score REAL CHECK (risk_score BETWEEN 0 AND 100),
    risk_flags TEXT,                             -- JSON list: low_liquidity, high_volatility, tf_conflict
    why_tags TEXT,                               -- JSON list (explainability)
    computed_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (symbol, datetime, context_timeframe)
);

-- --------------------------------------------------------------- portfolio
CREATE TABLE IF NOT EXISTS portfolio (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    portfolio_name TEXT NOT NULL DEFAULT 'default',
    symbol TEXT NOT NULL REFERENCES tickers(symbol) ON UPDATE CASCADE,
    status TEXT NOT NULL DEFAULT 'candidate' CHECK (status IN ('candidate','holding','closed')),
    rank INTEGER,
    target_weight REAL CHECK (target_weight BETWEEN 0 AND 1),
    quantity INTEGER DEFAULT 0 CHECK (quantity >= 0),
    avg_cost REAL,
    opened_at TEXT, closed_at TEXT,
    notes TEXT,
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (portfolio_name, symbol, status)
);

-- --------------------------------------------------------------- operations (additions to the 13 required tables)
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL DEFAULT (datetime('now')),
    actor TEXT NOT NULL DEFAULT 'system',        -- system | scheduler | user
    event_type TEXT NOT NULL,                    -- refresh_start, refresh_end, provider_fallback, validation_reject, ...
    entity TEXT,                                 -- symbol / table / engine
    details_json TEXT
);
CREATE INDEX IF NOT EXISTS ix_audit_ts ON audit_log (ts);

CREATE TABLE IF NOT EXISTS ingest_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at TEXT,
    kind TEXT NOT NULL CHECK (kind IN ('demo','csv','api')),
    status TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running','ok','failed')),
    rows_written INTEGER DEFAULT 0,
    rows_rejected INTEGER DEFAULT 0,
    message TEXT
);

-- v2: corporate-action price adjustments detected by the DSE updater (bonus / rights / split).
-- Bars dated before ex_date are multiplied by `ratio` (prices) and divided by it (volume), matching the
-- back-adjusted history in dse_data.csv. One row per (symbol, ex_date) keeps re-runs idempotent.
CREATE TABLE IF NOT EXISTS price_adjustments (
    symbol TEXT NOT NULL REFERENCES tickers(symbol) ON UPDATE CASCADE,
    ex_date TEXT NOT NULL,
    ratio REAL NOT NULL CHECK (ratio > 0),
    prev_close REAL,
    ycp REAL,
    detected_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (symbol, ex_date)
);

-- v3: saved screener filters (the user's own choices, not market data, so never rebuilt from ohlcv).
CREATE TABLE IF NOT EXISTS saved_screens (
    name TEXT PRIMARY KEY,
    filters_json TEXT NOT NULL,                  -- screener filters as JSON (see backend services/screener.py)
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- v4: watchlists and the trade journal behind the portfolio tracker (user data, never rebuilt from ohlcv).
CREATE TABLE IF NOT EXISTS watchlist (
    list_name TEXT NOT NULL DEFAULT 'default',
    symbol TEXT NOT NULL REFERENCES tickers(symbol) ON UPDATE CASCADE,
    note TEXT,
    added_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (list_name, symbol)
);

-- Holdings and profit/loss are derived from this journal (average-cost method), with quantities and prices restated
-- through price_adjustments so a bonus or rights issue does not distort P/L.
CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    portfolio_name TEXT NOT NULL DEFAULT 'default',
    symbol TEXT NOT NULL REFERENCES tickers(symbol) ON UPDATE CASCADE,
    side TEXT NOT NULL CHECK (side IN ('buy','sell')),
    quantity REAL NOT NULL CHECK (quantity > 0),
    price REAL NOT NULL CHECK (price > 0),
    fees REAL NOT NULL DEFAULT 0 CHECK (fees >= 0),
    trade_date TEXT NOT NULL,
    note TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS ix_trades_portfolio ON trades (portfolio_name, symbol, trade_date);

-- v5: company news, disclosures and financial data from the public company pages of www.dse.com.bd.
-- Raw facts as published (plus fields parsed from the text by simple patterns); the event study is computed from
-- these and ohlcv on request and never stored. `symbol` has no FK: the feed also carries codes we hold no prices for.
CREATE TABLE IF NOT EXISTS company_news (
    id TEXT PRIMARY KEY,                         -- hash of symbol, date, title and body (the same item from two pages is one row)
    source_id TEXT,
    symbol TEXT NOT NULL,
    published_date TEXT NOT NULL,
    published_time TEXT,                         -- HH:MM when the market feed gave it
    category TEXT,                               -- DSE's own label: Notice, Dividend, Financials, Price sensitive, ...
    event_type TEXT NOT NULL,                    -- normalised: earnings, dividend, corporate_action, agm, board_meeting, rating, ...
    title TEXT NOT NULL,
    body TEXT,
    record_date TEXT,                            -- parsed from the text
    cash_dividend_pct REAL,
    stock_dividend_pct REAL,
    eps REAL,                                    -- EPS of the period reported, and of the comparable period
    eps_prev REAL,
    nav REAL,
    sentiment REAL,                              -- keyword-based score in [-1, 1] (see services/dse_company.py)
    sentiment_label TEXT,
    source TEXT NOT NULL DEFAULT 'dse',
    fetched_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS ix_company_news_symbol ON company_news (symbol, published_date);
CREATE INDEX IF NOT EXISTS ix_company_news_date ON company_news (published_date);

CREATE TABLE IF NOT EXISTS company_profile (
    symbol TEXT PRIMARY KEY,
    name TEXT, sector TEXT, category TEXT, board TEXT, year_end TEXT,
    face_value REAL, paid_up_capital REAL, market_cap REAL, price REAL,
    eps REAL, nav REAL, pe REAL, dividend_yield REAL, free_float REAL,
    week_high52 REAL, week_low52 REAL, agm_date TEXT, listing_year INTEGER,
    as_of TEXT,                                  -- DSE's own as-of date for the figures
    share_pattern_json TEXT, interim_json TEXT,
    fetched_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS company_financials (     -- audited figures per financial year
    symbol TEXT NOT NULL, year INTEGER NOT NULL,
    eps REAL, eps_restated REAL, nav REAL, profit_mn REAL, pe REAL, dividend_text TEXT, dividend_yield REAL,
    fetched_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (symbol, year)
);

CREATE TABLE IF NOT EXISTS company_dividends (
    symbol TEXT NOT NULL, year INTEGER NOT NULL,
    cash_pct REAL, stock_pct REAL, yield_pct REAL, rights TEXT,
    fetched_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (symbol, year)
);

-- One row per share: when its company page was last tried and last read successfully (drives incremental refreshes).
CREATE TABLE IF NOT EXISTS company_fetch_log (
    symbol TEXT PRIMARY KEY,
    last_attempt TEXT, last_success TEXT,
    status TEXT, message TEXT, announcements INTEGER
);

-- Last run of each news job (poll, full refresh), kept across restarts for the status panel.
CREATE TABLE IF NOT EXISTS news_jobs (
    job TEXT PRIMARY KEY,
    started_at TEXT, finished_at TEXT,
    status TEXT, message TEXT, details_json TEXT
);

-- v6: the AI fund manager (backend services/fund_manager.py). One row per run and one per recommended share. The track
-- record (returns after 1/5/10 trading days, stop/target hits, DSEX comparison) is computed from ohlcv on request.
CREATE TABLE IF NOT EXISTS fund_manager_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at TEXT,
    as_of TEXT,                                  -- last stored trading day the analysis used
    trigger TEXT NOT NULL DEFAULT 'user',        -- user | scheduled
    model TEXT,
    status TEXT NOT NULL,                        -- running | ok | no_candidate | failed | capped
    risk_level TEXT,                             -- low | medium | high (the agent's view of market risk)
    market_view TEXT,
    summary TEXT,
    report_json TEXT,
    steps INTEGER NOT NULL DEFAULT 0,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0,
    trace_json TEXT,                             -- tool calls made (name, arguments, size of the answer), no raw data
    error TEXT,
    -- v8: what data the report was made from, so it is reused until new data arrives (one paid run per data day)
    data_key TEXT,                               -- '<last price date>|<Top 10 list date or ->'
    top10_as_of TEXT,                            -- date of the Top 10 list in the briefing (NULL: none stored)
    models_used TEXT                             -- comma-separated models that actually answered
);
CREATE INDEX IF NOT EXISTS ix_fund_manager_runs_asof ON fund_manager_runs (as_of, status);

CREATE TABLE IF NOT EXISTS fund_manager_picks (
    run_id INTEGER NOT NULL REFERENCES fund_manager_runs(id) ON DELETE CASCADE,
    rank INTEGER NOT NULL,
    symbol TEXT NOT NULL,
    as_of TEXT NOT NULL,                         -- price date of the recommendation
    entry_price REAL NOT NULL,                   -- close on as_of
    stop_loss REAL,                              -- from the rule-based risk engine, never from the language model
    target REAL,
    allocation_pct REAL,
    conviction INTEGER,
    engine_action TEXT, engine_score REAL, engine_risk_score REAL,
    rationale TEXT, invalidation TEXT, evidence_json TEXT,
    PRIMARY KEY (run_id, symbol)
);
CREATE INDEX IF NOT EXISTS ix_fund_manager_picks_symbol ON fund_manager_picks (symbol, as_of);

-- v7: Top 10 ranking model (backend/app/services/ranking). Model versions with the metrics that justified them, the
-- walk-forward backtests, the daily Top 10 lists (immutable once written) and their outcomes, and the job log.
CREATE TABLE IF NOT EXISTS rank_models (
    version TEXT PRIMARY KEY,                    -- rank-YYYYMMDD-HHMMSS
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    status TEXT NOT NULL CHECK (status IN ('production','retired','rejected')),
    train_from TEXT, train_to TEXT, n_rows INTEGER,
    backtest_id INTEGER,                         -- the walk-forward run that justified (or rejected) it
    description_json TEXT,                       -- chosen family, hyperparameters, liquidity floor, gate, validation scores
    metrics_json TEXT,                           -- backtest summary
    decision TEXT,                               -- why it was promoted or not
    promoted_at TEXT, retired_at TEXT,
    artifact BLOB                                -- the fitted model (pickle written by ranking/model.py only)
);

CREATE TABLE IF NOT EXISTS rank_backtests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    date_from TEXT, date_to TEXT,
    summary_json TEXT NOT NULL,
    folds_json TEXT
);

CREATE TABLE IF NOT EXISTS rank_backtest_daily (
    backtest_id INTEGER NOT NULL REFERENCES rank_backtests(id) ON DELETE CASCADE,
    date TEXT NOT NULL,                          -- the day the list was made; returns are to the next session
    top_ret REAL, top_open_ret REAL, market_ret REAL, market_vw_ret REAL, excess REAL,
    turnover_cost REAL, net_ret REAL, net_excess REAL, ic REAL, dsex_ret REAL,
    n_picks INTEGER, hits INTEGER, ups INTEGER,
    picks TEXT,                                  -- JSON list of codes, best first
    PRIMARY KEY (backtest_id, date)
);

CREATE TABLE IF NOT EXISTS top10_predictions (
    as_of TEXT NOT NULL,                         -- last session whose prices were used
    rank INTEGER NOT NULL,
    symbol TEXT NOT NULL,
    model_version TEXT NOT NULL,
    score REAL NOT NULL,                         -- combined within-day percentile (0..1)
    p_beat REAL, p_up REAL,                      -- calibrated P(beats the market average) and P(rises) next session
    high_confidence INTEGER NOT NULL DEFAULT 0,
    close REAL NOT NULL,                         -- close on as_of, as stored then
    sector TEXT, category TEXT,
    reasons_json TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (as_of, rank),
    UNIQUE (as_of, symbol)
);
-- A published list never changes: refuse edits and deletes of its rows.
CREATE TRIGGER IF NOT EXISTS top10_predictions_no_update BEFORE UPDATE ON top10_predictions
BEGIN SELECT RAISE(ABORT, 'top10_predictions rows are immutable'); END;
CREATE TRIGGER IF NOT EXISTS top10_predictions_no_delete BEFORE DELETE ON top10_predictions
BEGIN SELECT RAISE(ABORT, 'top10_predictions rows are immutable'); END;

CREATE TABLE IF NOT EXISTS top10_outcomes (
    as_of TEXT NOT NULL,
    symbol TEXT NOT NULL,
    eval_date TEXT NOT NULL,                     -- the next session
    next_close REAL,
    ret REAL,                                    -- close-to-close return as_of -> eval_date
    market_ret REAL,                             -- equal-weighted average of the liquid market that session
    excess REAL,
    beat INTEGER, up INTEGER, traded INTEGER,
    evaluated_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (as_of, symbol),
    FOREIGN KEY (as_of, symbol) REFERENCES top10_predictions (as_of, symbol)
);

CREATE TABLE IF NOT EXISTS rank_jobs (
    job TEXT PRIMARY KEY,                        -- daily | train
    started_at TEXT, finished_at TEXT,
    status TEXT, message TEXT, details_json TEXT
);

-- The newest full-market signal scan, stored by the background job after each data update so that every API worker
-- process serves the signals page and portfolio plans from it instead of re-analysing ~400 shares (v9).
CREATE TABLE IF NOT EXISTS signal_scans (
    scan_id TEXT PRIMARY KEY,                    -- hash of (data version, engine settings, AI model version)
    signals_json TEXT NOT NULL,
    skipped_json TEXT NOT NULL,
    computed_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL DEFAULT (datetime('now')),
    description TEXT
);
