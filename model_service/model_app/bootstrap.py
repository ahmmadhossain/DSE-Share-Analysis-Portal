"""Container start-up: train once if no artifact exists yet, never block the service from starting."""

import logging
import os
from pathlib import Path

from .training import NotEnoughData, train

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("model.bootstrap")

if __name__ == "__main__":
    art = os.getenv("ARTIFACT_DIR", "/artifacts")
    if (Path(art) / "model.joblib").exists():
        log.info("artifact found, skipping training")
    else:
        try:
            train(os.getenv("DB_PATH", "/data/dse.db"), art)
        except NotEnoughData as exc:
            log.warning("starting without a model: %s", exc)
