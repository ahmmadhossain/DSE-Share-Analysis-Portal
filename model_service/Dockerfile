# syntax=docker/dockerfile:1
# ---- build stage: install dependencies into an isolated virtualenv ----
FROM python:3.12.16-slim AS builder
ENV PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
COPY model_service/requirements.txt /tmp/requirements.txt
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install -r /tmp/requirements.txt

# ---- runtime stage: no build tooling, non-root user ----
FROM python:3.12.16-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app/core:/app/model_service \
    PATH="/opt/venv/bin:$PATH"
RUN useradd --create-home --uid 1000 appuser && mkdir /data /artifacts && chown appuser /data /artifacts
COPY --from=builder /opt/venv /opt/venv
WORKDIR /app/model_service
COPY core /app/core
COPY model_service /app/model_service
USER appuser
EXPOSE 8001
HEALTHCHECK --interval=10s --timeout=5s --start-period=180s --retries=5 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://localhost:8001/health', timeout=4).status == 200 else 1)"
# Train once on first start (if an artifact is missing), then serve.
CMD ["sh", "-c", "python -m model_app.bootstrap && uvicorn model_app.main:app --host 0.0.0.0 --port 8001"]
