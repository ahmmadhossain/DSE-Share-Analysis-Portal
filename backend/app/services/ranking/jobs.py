"""Background job: after each DSE end-of-day update (and once at start-up), evaluate the lists whose next session has
arrived, retrain when the production model is RANK_RETRAIN_DAYS old (or missing), and store the new Top 10.
A fallback check every FALLBACK_HOURS covers updates made outside the scheduler (command line, Data page)."""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta

from dse_core.db import get_connection

from . import service, store

log = logging.getLogger("backend.ranking")
FALLBACK_HOURS = 3


class RankingJob:
    def __init__(self, db_path: str, startup_delay_s: int = 120):
        self.db_path, self.startup_delay_s = db_path, startup_delay_s
        self._stop, self._wake = threading.Event(), threading.Event()
        self._thread: threading.Thread | None = None
        self.next_check: datetime | None = None
        self.last_cycle: dict | None = None
        self.after_cycle = None  # optional callable run after each cycle (the daily AI fund manager report)

    def trigger(self) -> None:
        """Called after a successful DSE update: run a cycle now."""
        self._wake.set()

    def cycle(self) -> dict:
        conn = get_connection(self.db_path)
        try:
            out = {}
            if service.needs_training(conn):
                log.info("ranking: training (no production model, or it is older than the retrain interval)")
                out["train"] = service.train(conn)
            out["daily"] = service.daily(conn)
            self.last_cycle = {"at": store.now()} | out
        except Exception:
            log.exception("ranking cycle crashed")
            out = {"status": "failed"}
        finally:
            conn.close()
        if self.after_cycle:
            try:
                self.after_cycle()
            except Exception:
                log.exception("after-cycle hook failed")
        return out

    def _loop(self) -> None:
        if self._stop.wait(self.startup_delay_s):
            return
        while not self._stop.is_set():
            self.cycle()
            self.next_check = datetime.now(store.DHAKA) + timedelta(hours=FALLBACK_HOURS)
            self._wake.wait(FALLBACK_HOURS * 3600)
            self._wake.clear()

    def schedule(self) -> dict:
        return {
            "after_each_dse_update": True,
            "fallback_hours": FALLBACK_HOURS,
            "next_check": self.next_check.isoformat(timespec="minutes") if self.next_check else None,
        }

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="dse-ranking-job", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
