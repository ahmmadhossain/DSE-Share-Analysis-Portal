# syntax=docker/dockerfile:1
# ---- build stage: install dependencies into an isolated virtualenv ----
FROM python:3.12.16-slim AS builder
ENV PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
COPY backend/requirements.txt /tmp/requirements.txt
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install -r /tmp/requirements.txt

# ---- runtime stage: no build tooling, non-root user ----
FROM python:3.12.16-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app/core:/app/backend \
    PATH="/opt/venv/bin:$PATH"
RUN useradd --create-home --uid 1000 appuser && mkdir /data && chown appuser /data
COPY --from=builder /opt/venv /opt/venv
WORKDIR /app/backend
COPY core /app/core
COPY backend /app/backend
USER appuser
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=5s --start-period=20s --retries=5 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://localhost:8000/health', timeout=4).status == 200 else 1)"
# API_WORKERS processes serve requests; one of them also runs the background jobs (see app/main.py).
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers ${API_WORKERS:-2} --limit-concurrency ${API_MAX_CONNECTIONS:-1000} --backlog 2048"]
