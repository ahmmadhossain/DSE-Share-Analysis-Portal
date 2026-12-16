#!/bin/sh
# Starts the portal inside the all-in-one container (see ../Dockerfile).
# Two processes: the backend API on 127.0.0.1:8000, which also serves the AI model at /_model (EMBED_MODEL_SERVICE=true)
# to save memory, and the Streamlit UI in the foreground on $PORT (default 8501), the only port exposed.
set -e
PORT="${PORT:-8501}"

echo "[start] backend API (+ embedded model service) on :8000"
(cd /app/backend && PYTHONPATH=/app/core:/app/backend:/app/model_service \
  uvicorn app.main:app --host 127.0.0.1 --port 8000) &

echo "[start] Streamlit UI on :$PORT"
cd /app/frontend
exec streamlit run app.py --server.address=0.0.0.0 --server.port="$PORT" --browser.gatherUsageStats=false
