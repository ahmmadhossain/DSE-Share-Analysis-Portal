"""In-process daily scheduler for the DSE updater (no cron needed inside Docker).

DSE trades Sunday-Thursday, 10:00-14:30 Asia/Dhaka. The job runs every day at AUTO_UPDATE_TIME (default 15:30
Dhaka time) and once shortly after start-up when the stored data is behind. Weekends and holidays simply fetch
nothing new. After each successful run it warms the signal cache (cheap when nothing changed) so the scanner is instant."""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta

from dse_core.db import get_connection

from . import updater

log = logging.getLogger("backend.scheduler")


class DailyUpdater:
    def __init__(self, db_path: str, client_factory, at: str = "15:30", on_success=None, startup_delay_s: int = 20):
        self.db_path, self.client_factory, self.on_success = db_path, client_factory, on_success
        self.hour, self.minute = (int(x) for x in at.split(":"))
        self.startup_delay_s = startup_delay_s
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.next_run: datetime | None = None

    def _next(self, now: datetime) -> datetime:
        run = now.replace(hour=self.hour, minute=self.minute, second=0, microsecond=0)
        return run if run > now else run + timedelta(days=1)

    def run_once(self, actor: str = "scheduler") -> dict:
        conn = get_connection(self.db_path)
        try:
            result = updater.update_to_date(conn, self.client_factory(), actor=actor)
        finally:
            conn.close()
        if result.get("status") == "ok" and self.on_success:
            try:
                self.on_success()
            except Exception:  # cache warm-up must never kill the scheduler
                log.exception("post-update hook failed")
        return result

    def _loop(self) -> None:
        if self._stop.wait(self.startup_delay_s):
            return
        conn = get_connection(self.db_path)
        try:
            behind = updater.data_status(conn)["days_behind"]
        finally:
            conn.close()
        if behind is None or behind > 0:
            log.info("start-up catch-up: data is %s day(s) behind", behind)
            self.run_once()
        while not self._stop.is_set():
            self.next_run = self._next(datetime.now(updater.DHAKA))
            log.info("next DSE update at %s", self.next_run.isoformat(timespec="minutes"))
            if self._stop.wait((self.next_run - datetime.now(updater.DHAKA)).total_seconds()):
                return
            self.run_once()

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="dse-daily-updater", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
