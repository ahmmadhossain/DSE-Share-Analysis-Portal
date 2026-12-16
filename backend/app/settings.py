"""Runtime configuration from environment variables (nothing secret is hard-coded)."""

import os

DB_PATH = os.getenv("DB_PATH", "/data/dse.db")
MODEL_URL = os.getenv("MODEL_URL", "http://model:8001")
# Single-container deployment (./Dockerfile, docker-compose.oracle.yml): serve the model service inside the backend process at /_model instead of as a
# third Python process (saves ~130 MB). Needs model_service on PYTHONPATH; MODEL_URL then points at /_model.
EMBED_MODEL_SERVICE = os.getenv("EMBED_MODEL_SERVICE", "false").lower() == "true"
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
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
# Incremental updates from the DSE website (www.dse.com.bd day-end archive).
DSE_BASE_URL = os.getenv("DSE_BASE_URL", "https://www.dse.com.bd")
AUTO_UPDATE = os.getenv("AUTO_UPDATE", "true").lower() == "true"
AUTO_UPDATE_TIME = os.getenv("AUTO_UPDATE_TIME", "15:30")  # Asia/Dhaka, after the 14:30 close
WARM_SIGNAL_CACHE = os.getenv("WARM_SIGNAL_CACHE", "true").lower() == "true"

# Optional second source (unverified format; see services/stockchartbd.py)
STOCKCHARTBD_URL = os.getenv("STOCKCHARTBD_URL", "https://stockchartbd.com/api/v1.php")
STOCKCHARTBD_HOURLY_BUDGET = int(os.getenv("STOCKCHARTBD_HOURLY_BUDGET", "100"))
