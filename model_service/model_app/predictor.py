from __future__ import annotations

import json
import logging
import time
from pathlib import Path

import joblib
import pandas as pd

from .training import predict_proba

log = logging.getLogger("model.predictor")
RELOAD_CHECK_S = 15.0


class Predictor:
    """Loads the trained artifact once; serves calibrated probabilities. When several API worker processes embed the
    model, the one that retrains reloads at once and the others pick the new file up within RELOAD_CHECK_S."""

    def __init__(self, artifact_dir: str):
        self.dir = Path(artifact_dir)
        self.artifact = None
        self._mtime: float | None = None
        self._checked = time.monotonic()
        self.reload()

    def _stamp(self) -> float | None:
        try:
            return (self.dir / "model.joblib").stat().st_mtime
        except OSError:
            return None

    def reload(self) -> bool:
        path = self.dir / "model.joblib"
        stamp = self._stamp()
        self.artifact = joblib.load(path) if path.exists() else None
        self._mtime = stamp
        return self.artifact is not None

    def _maybe_reload(self) -> None:
        now = time.monotonic()
        if now - self._checked < RELOAD_CHECK_S:
            return
        self._checked = now
        if self._stamp() != self._mtime:
            try:
                self.reload()
            except Exception:  # a file still being written by another process: keep the old model, retry later
                log.warning("model file changed but could not be loaded yet", exc_info=True)

    @property
    def loaded(self) -> bool:
        self._maybe_reload()
        return self.artifact is not None

    def predict(self, features: dict) -> dict:
        if not self.loaded:
            raise RuntimeError("model not trained")
        missing = [c for c in self.artifact["features"] if c not in features or features[c] is None]
        if missing:
            raise ValueError(f"missing features: {missing}")
        X = pd.DataFrame([{c: float(features[c]) for c in self.artifact["features"]}])
        b = self.artifact["bundles"]
        return {
            "p_success": round(float(predict_proba(b["success"], X)[0]), 4),
            "p_stop": round(float(predict_proba(b["stop_hit"], X)[0]), 4),
            "base_rate": round(b["success"]["base_rate"], 4),
            "model_version": self.artifact["version"],
            "trusted_success": bool(b["success"].get("trusted")),
            "trusted_stop": bool(b["stop_hit"].get("trusted")),
        }

    def metrics(self) -> dict | None:
        p = self.dir / "metrics.json"
        return json.loads(p.read_text()) if p.exists() else None
