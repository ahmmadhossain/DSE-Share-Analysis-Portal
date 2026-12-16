"""Top 10 ranking model: ranks every eligible DSE share by its expected next-session return relative to the market.

Modules:
  config    tunable settings (environment variables) and the fixed search space
  features  causal per-share, per-day features and the next-session target (no look-ahead)
  model     the ranking models (ridge, gradient boosting, ensemble), calibration and per-pick reasons
  backtest  strict walk-forward backtest with nested model selection, baselines and cost-aware metrics
  store     SQLite reads and writes (models, backtests, immutable daily lists and their outcomes)
  service   what the API, the scheduler and other modules call (train, generate, evaluate, status)
  jobs      the background job that runs after each DSE end-of-day update

It only reads prices, news and ticker metadata, and never changes the signal engine, the risk engine or the AI model."""
