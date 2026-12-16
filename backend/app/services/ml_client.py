"""HTTP client for the model service. Failure never breaks analysis: callers get None and fall back to rules."""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request

log = logging.getLogger("backend.ml")


class ModelServiceError(RuntimeError):
    pass


class ModelClient:
    def __init__(self, base_url: str, timeout: float = 3.0, cooldown: float = 30.0, api_key: str = ""):
        self.base_url, self.timeout, self.cooldown = base_url.rstrip("/"), timeout, cooldown
        self.headers = {"Content-Type": "application/json", **({"X-API-Key": api_key} if api_key else {})}
        self._down_until = 0.0

    def _request(self, method: str, path: str, body: dict | None = None, timeout: float | None = None) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base_url + path, data=data, method=method, headers=self.headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:  # nosec B310
                return json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:300]
            raise ModelServiceError(f"{exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise ModelServiceError(f"unreachable: {exc}") from exc

    def predict(self, features: dict) -> dict | None:
        if time.monotonic() < self._down_until:
            return None
        try:
            return self._request("POST", "/predict", {"features": features})
        except ModelServiceError as exc:
            log.warning("model predict failed, using rule-based confidence only: %s", exc)
            if "unreachable" in str(exc):
                self._down_until = time.monotonic() + self.cooldown
            return None

    def health(self) -> dict:
        try:
            return {"reachable": True, **self._request("GET", "/health", timeout=1.5)}
        except ModelServiceError:
            return {"reachable": False, "model_loaded": False}

    def info(self) -> dict:
        return self._request("GET", "/model-info")

    def train(self) -> dict:
        self._down_until = 0.0
        return self._request("POST", "/train", {}, timeout=1800)  # full DSE universe: a few minutes
