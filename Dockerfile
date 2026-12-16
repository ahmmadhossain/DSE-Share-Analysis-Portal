# syntax=docker/dockerfile:1
# Production image: the whole portal in one container (used by docker-compose.oracle.yml, see docs/ORACLE_DEPLOY.md).
# It runs the backend API (127.0.0.1:8000, with the model service embedded at /_model) and the Streamlit UI on $PORT.
# Builds on linux/amd64 and linux/arm64. For development, `docker compose up --build` runs the three services separately.

# ---- build stage: install every service's dependencies into one virtualenv ----
FROM python:3.12.16-slim AS builder
ENV PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
COPY backend/requirements.txt /tmp/req-backend.txt
COPY model_service/requirements.txt /tmp/req-model.txt
COPY frontend/requirements.txt /tmp/req-frontend.txt
RUN pip install -r /tmp/req-backend.txt -r /tmp/req-model.txt -r /tmp/req-frontend.txt

# ---- runtime stage: no build tooling, non-root user ----
FROM python:3.12.16-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH="/opt/venv/bin:$PATH" \
    DB_PATH=/data/dse.db ARTIFACT_DIR=/artifacts DSE_CSV_PATH=/seed/dse_data.csv \
    MODEL_URL=http://127.0.0.1:8000/_model EMBED_MODEL_SERVICE=true API_URL=http://127.0.0.1:8000 \
    TZ=Asia/Dhaka PORT=8501 \
    TRAIN_MAX_BARS=500 \
    MALLOC_ARENA_MAX=2 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
# MALLOC_ARENA_MAX=2: glibc otherwise keeps one memory arena per thread (FastAPI's thread pool), which never shrinks.
# *_NUM_THREADS=1: one compute thread for numpy/scikit-learn, so model training does not multiply its buffers per core.
# TRAIN_MAX_BARS=500 (about 2 years per share) keeps AI-model training under ~250 MB so the portal fits in 512 MB-1 GB.
# On a bigger host set TRAIN_MAX_BARS=1500 for more history (docker-compose.oracle.yml does).
RUN useradd --create-home --uid 1000 appuser \
    && mkdir -p /data /artifacts /seed && chown appuser /data /artifacts /seed
COPY --from=builder /opt/venv /opt/venv
WORKDIR /app
COPY core /app/core
COPY backend /app/backend
COPY model_service /app/model_service
COPY frontend /app/frontend
COPY deploy/start-all.sh /app/start-all.sh
RUN chmod +x /app/start-all.sh
USER appuser
EXPOSE 8501
HEALTHCHECK --interval=15s --timeout=5s --start-period=60s --retries=5 \
  CMD python -c "import os,urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://localhost:%s/_stcore/health' % os.environ.get('PORT','8501'), timeout=4).status == 200 else 1)"
CMD ["/app/start-all.sh"]
