"""Runtime configuration from environment variables (nothing secret is hard-coded)."""

import os

DB_PATH = os.getenv("DB_PATH", "/data/dse.db")
MODEL_URL = os.getenv("MODEL_URL", "http://model:8001")
# Single-container deployment (./Dockerfile, docker-compose.oracle.yml): serve the model service inside the backend process at /_model instead of as a
# third Python process (saves ~130 MB). Needs model_service on PYTHONPATH; MODEL_URL then points at /_model.
EMBED_MODEL_SERVICE = os.getenv("EMBED_MODEL_SERVICE", "false").lower() == "true"
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
# Optional shared secret. When set, every request except /health and the API docs must send it in the X-API-Key header
# (the Streamlit UI and the model client do so automatically). Empty (default): the API is open, as before; keep it
# on 127.0.0.1 or a private network then. Generate one with: python -c "import secrets; print(secrets.token_urlsafe(32))"
API_KEY = os.getenv("API_KEY", "").strip()
DEFAULT_CAPITAL = float(os.getenv("DEFAULT_CAPITAL", "1000000"))
# CSV upload (POST /data/import). The body is streamed to a temp file, so a large limit costs disk, not memory.
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_BYTES", str(300_000_000)))  # 300 MB: the full dse_data.csv is ~90 MB
# DSE-layout uploads bigger than this go through the bulk importer (same path as dse_data.csv) instead of row-by-row.
SMALL_UPLOAD_BYTES = int(os.getenv("SMALL_UPLOAD_BYTES", str(5_000_000)))

# Real DSE data -----------------------------------------------------------------------------------------------
# Historical daily file imported automatically into an empty database on first start (Date,Scrip,Open,High,Low,Close,Volume).
DSE_CSV_PATH = os.getenv("DSE_CSV_PATH", "/seed/dse_data.csv")
# Optional https:// link to the same file (.csv, .csv.gz or .zip), downloaded and imported on first start when
# DSE_CSV_PATH does not exist, e.g. on a host where the file cannot be mounted.
DSE_CSV_URL = os.getenv("DSE_CSV_URL", "").strip()
# POST /data/import-url and DSE_CSV_URL only fetch https:// files from public hosts (no localhost, private network or
# cloud metadata addresses, redirects included). true: also allow private addresses, e.g. a file server on your LAN.
ALLOW_PRIVATE_IMPORT_URLS = os.getenv("ALLOW_PRIVATE_IMPORT_URLS", "false").lower() == "true"
# Incremental updates from the DSE website (www.dse.com.bd day-end archive).
DSE_BASE_URL = os.getenv("DSE_BASE_URL", "https://www.dse.com.bd")
AUTO_UPDATE = os.getenv("AUTO_UPDATE", "true").lower() == "true"
AUTO_UPDATE_TIME = os.getenv("AUTO_UPDATE_TIME", "15:30")  # Asia/Dhaka, after the 14:30 close
WARM_SIGNAL_CACHE = os.getenv("WARM_SIGNAL_CACHE", "true").lower() == "true"

# Load shedding per API worker process (see main.shed_load): requests running at once, requests allowed to wait for a
# slot, and the longest wait before answering 503. The worker count itself is API_WORKERS (deploy/start-all.sh).
MAX_CONCURRENT_REQUESTS = int(os.getenv("MAX_CONCURRENT_REQUESTS", "8"))
MAX_QUEUED_REQUESTS = int(os.getenv("MAX_QUEUED_REQUESTS", "200"))
QUEUE_TIMEOUT_S = float(os.getenv("QUEUE_TIMEOUT_S", "10"))
# Encoded answers of the read-only market endpoints kept per worker (app/http_cache.py); 0 turns the cache off.
RESPONSE_CACHE_MB = float(os.getenv("RESPONSE_CACHE_MB", "64"))

# Company news, disclosures and financials from the public DSE company pages (services/company_data.py).
# Follows AUTO_UPDATE unless set on its own; the poll reads one page, the daily refresh one page per share.
NEWS_AUTO_UPDATE = os.getenv("NEWS_AUTO_UPDATE", os.getenv("AUTO_UPDATE", "true")).lower() == "true"
NEWS_POLL_MINUTES = int(os.getenv("NEWS_POLL_MINUTES", "30"))  # market news feed, Sun-Thu 09:00-18:00 (3-hourly otherwise)
NEWS_REFRESH_TIME = os.getenv("NEWS_REFRESH_TIME", "16:30")  # Asia/Dhaka: re-read the company pages not read for 20 hours
NEWS_SYMBOLS = [s.strip().upper() for s in os.getenv("NEWS_SYMBOLS", "").split(",") if s.strip()]  # empty: every active share
NEWS_REQUEST_GAP_S = float(os.getenv("NEWS_REQUEST_GAP_S", "1.5"))  # seconds between two requests to www.dse.com.bd

# Optional second source (unverified format; see services/stockchartbd.py)
STOCKCHARTBD_URL = os.getenv("STOCKCHARTBD_URL", "https://stockchartbd.com/api/v1.php")
STOCKCHARTBD_HOURLY_BUDGET = int(os.getenv("STOCKCHARTBD_HOURLY_BUDGET", "100"))

# AI fund manager (optional; services/fund_manager.py). A language model reads the rule-based signals, risk plans, sector
# and company data through read-only tools and writes a ranked report. Empty LLM_API_KEY: the feature is off and the rest
# of the portal works as before. The key is a secret: keep it in the git-ignored .env only (see SECURITY.md).
LLM_API_KEY = os.getenv("LLM_API_KEY", "").strip()
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "").strip()  # OpenAI-compatible endpoint, e.g. https://<provider>/v1
# Model ids are any id the provider lists at <LLM_BASE_URL>/models. "auto" means the provider's most popular model,
# looked up once a day from LLM_POPULAR_MODEL_URL and checked against the key's model list (services/popular_model.py).
LLM_MODEL = os.getenv("LLM_MODEL", "auto").strip()  # writes the final report
# Model for the research steps (tool calls); empty: LLM_MODEL does everything. If the key may not use it, the research
# falls back to LLM_MODEL automatically.
LLM_RESEARCH_MODEL = os.getenv("LLM_RESEARCH_MODEL", "auto").strip()
# Comma-separated models tried in order when the chosen one is not allowed for the key or keeps failing
LLM_FALLBACK_MODELS = [m.strip() for m in os.getenv("LLM_FALLBACK_MODELS", "deepseek-v4.1-flash-1214").split(",") if m.strip()]
# How "auto" picks: "popular" (the most used model) or "cheap_efficient" (the cheapest of the LLM_AUTO_TOP_N most used
# models with tool use, structured output and LLM_AUTO_MIN_CONTEXT tokens of context). Either way the model must be
# listed for the key and pass a quick live tool-call and JSON check (at most LLM_AUTO_MAX_PROBES models are checked).
LLM_AUTO_STRATEGY = os.getenv("LLM_AUTO_STRATEGY", "cheap_efficient").strip().lower()
LLM_AUTO_TOP_N = int(os.getenv("LLM_AUTO_TOP_N", "10"))
LLM_AUTO_MAX_PROBES = int(os.getenv("LLM_AUTO_MAX_PROBES", "3"))
LLM_AUTO_MIN_CONTEXT = int(os.getenv("LLM_AUTO_MIN_CONTEXT", "128000"))
LLM_MODEL_CATALOG_URL = os.getenv("LLM_MODEL_CATALOG_URL", "https://api.cheaperinference.com/public/models").strip()
# Where "auto" finds the most used models: a public rankings page ranked by token volume (24h, 7d or 30d)
LLM_POPULAR_MODEL_URL = os.getenv("LLM_POPULAR_MODEL_URL", "https://www.cheaperinference.com/model-rankings?type=text").strip()
LLM_POPULAR_MODEL_PERIOD = os.getenv("LLM_POPULAR_MODEL_PERIOD", "24h").strip()
LLM_POPULAR_MODEL_REFRESH_H = float(os.getenv("LLM_POPULAR_MODEL_REFRESH_H", "24"))
# Used by "auto" whenever the lookup fails or the ranked model is not available to the key
LLM_POPULAR_MODEL_FALLBACK = os.getenv("LLM_POPULAR_MODEL_FALLBACK", "deepseek-v4.1-flash-1214").strip()
LLM_TIMEOUT_S = float(os.getenv("LLM_TIMEOUT_S", "120"))  # one model call
FUND_MANAGER_MAX_STEPS = int(os.getenv("FUND_MANAGER_MAX_STEPS", "10"))  # model calls per run, the final report included
FUND_MANAGER_MAX_COST_USD = float(os.getenv("FUND_MANAGER_MAX_COST_USD", "0.60"))  # hard spending cap per run
FUND_MANAGER_MAX_TOKENS = int(os.getenv("FUND_MANAGER_MAX_TOKENS", "200000"))  # prompt + completion tokens per run
FUND_MANAGER_DEADLINE_S = float(os.getenv("FUND_MANAGER_DEADLINE_S", "600"))  # wall-clock limit per run
FUND_MANAGER_RUNS_PER_HOUR = int(os.getenv("FUND_MANAGER_RUNS_PER_HOUR", "4"))  # rate limit of POST /fund-manager/run
# Used to estimate the cost when the provider does not report it (USD per million tokens; defaults: list price of a large model)
LLM_PRICE_INPUT_PER_M = float(os.getenv("LLM_PRICE_INPUT_PER_M", "5"))
LLM_PRICE_OUTPUT_PER_M = float(os.getenv("LLM_PRICE_OUTPUT_PER_M", "25"))
# true (default; only when LLM_API_KEY is set): make the day's report once, right after the daily DSE update and the Top 10
# list. It is saved and reused, with no model call, until newer prices arrive. false: reports are made only by hand.
FUND_MANAGER_AUTO_RUN = os.getenv("FUND_MANAGER_AUTO_RUN", "true").lower() == "true"
