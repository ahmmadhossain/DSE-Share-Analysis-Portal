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
