"""Model service: calibrated probabilities from the gradient-boosting model."""

from __future__ import annotations

import logging
import os
import threading

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from dse_core.memory import HEAVY_JOB_LOCK, release_memory

from .predictor import Predictor
from .training import NotEnoughData, train

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("model.api")

DB_PATH = os.getenv("DB_PATH", "/data/dse.db")
ARTIFACT_DIR = os.getenv("ARTIFACT_DIR", "/artifacts")

app = FastAPI(title="DSE Model Service", version="1.0.0")
predictor = Predictor(ARTIFACT_DIR)


class PredictRequest(BaseModel):
    features: dict[str, float | None]


@app.get("/health")
def health():
    return {"status": "ok", "model_loaded": predictor.loaded}


@app.get("/model-info")
def model_info():
    m = predictor.metrics()
    if m is None:
        raise HTTPException(404, "model not trained yet")
    return m


@app.post("/predict")
def predict(req: PredictRequest):
    if not predictor.loaded:
        raise HTTPException(503, "model not trained yet")
    try:
        return predictor.predict(req.features)
    except ValueError as exc:
        raise HTTPException(422, str(exc))


_train_lock = threading.Lock()


@app.post("/train")
def retrain():
    # One training run at a time: two overlapping runs would double the memory peak (fatal on a 512 MB host).
    if not _train_lock.acquire(blocking=False):
        raise HTTPException(409, "training is already running; try again in a few minutes")
    try:
        with HEAVY_JOB_LOCK:  # never alongside a full-market scan in the same process
            report = train(DB_PATH, ARTIFACT_DIR)
    except NotEnoughData as exc:
        raise HTTPException(422, str(exc))
    finally:
        _train_lock.release()
        release_memory()
    predictor.reload()
    return report
