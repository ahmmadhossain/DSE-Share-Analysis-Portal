#!/bin/sh
# Starts the portal inside the all-in-one container (see ../Dockerfile).
# Two processes: the backend API on 127.0.0.1:8000, which also embeds the AI model (EMBED_MODEL_SERVICE=true) to save
# memory, and the Streamlit UI in the foreground on $PORT (default 8501), the only port exposed.
#
# API_WORKERS: backend worker processes (default: one per CPU, at most 4, and only as many as the memory allows at
# ~350 MB each, keeping ~700 MB for Streamlit and the OS). One worker runs the background jobs; all serve requests.
set -e
PORT="${PORT:-8501}"

if [ -z "${API_WORKERS:-}" ]; then
  CPUS=$(nproc 2>/dev/null || echo 1)
  MEM_MB=$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo 2>/dev/null || echo 1024)
  # A container memory limit (cgroup v2) caps what the host reports.
  if [ -r /sys/fs/cgroup/memory.max ] && [ "$(cat /sys/fs/cgroup/memory.max)" != "max" ]; then
    LIMIT_MB=$(( $(cat /sys/fs/cgroup/memory.max) / 1048576 ))
    [ "$LIMIT_MB" -lt "$MEM_MB" ] && MEM_MB=$LIMIT_MB
  fi
  BY_MEM=$(( (MEM_MB - 700) / 350 ))
  API_WORKERS=$CPUS
  [ "$API_WORKERS" -gt 4 ] && API_WORKERS=4
  [ "$API_WORKERS" -gt "$BY_MEM" ] && API_WORKERS=$BY_MEM
  [ "$API_WORKERS" -lt 1 ] && API_WORKERS=1
fi

echo "[start] backend API (+ embedded model) on :8000 with $API_WORKERS worker(s)"
(cd /app/backend && PYTHONPATH=/app/core:/app/backend:/app/model_service \
  uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers "$API_WORKERS" \
    --limit-concurrency "${API_MAX_CONNECTIONS:-1000}" --backlog 2048 --timeout-keep-alive 15) &

echo "[start] Streamlit UI on :$PORT"
cd /app/frontend
exec streamlit run app.py --server.address=0.0.0.0 --server.port="$PORT" --browser.gatherUsageStats=false
