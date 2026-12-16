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
    source      TEXT NOT NULL,          -- provider tag: firstapi | dse | stocknow | lankabd | synthetic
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

CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL DEFAULT (datetime('now')),
    description TEXT
);
