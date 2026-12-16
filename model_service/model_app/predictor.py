from __future__ import annotations

import json
from pathlib import Path

import joblib
import pandas as pd

from .training import predict_proba


class Predictor:
    """Loads the trained artifact once; serves calibrated probabilities."""

    def __init__(self, artifact_dir: str):
        self.dir = Path(artifact_dir)
        self.artifact = None
        self.reload()

    def reload(self) -> bool:
        path = self.dir / "model.joblib"
        self.artifact = joblib.load(path) if path.exists() else None
        return self.artifact is not None

    @property
    def loaded(self) -> bool:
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
