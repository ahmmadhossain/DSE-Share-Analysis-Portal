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


class NewsUpdater:
    """Keeps company news and financials current from the DSE company pages (services/company_data.py).

    * every `poll_minutes` during the trading week's working hours (Sun-Thu 09:00-18:00 Dhaka), and every
      OFF_HOURS_POLL_MINUTES otherwise: one request to the market news feed, plus a re-read of any company that just
      published results or a dividend;
    * daily at `refresh_at` (default 16:30, after the price update) and once at start-up: re-read every company page
      not read in the last 20 hours, spaced out by the client's request gap (a full pass takes 10-15 minutes).
    Failures are recorded and retried at the next slot; the stored data is never cleared."""

    OFF_HOURS_POLL_MINUTES = 180

    def __init__(
        self, db_path: str, client_factory, poll_minutes: int = 30, refresh_at: str = "16:30", symbols=None, startup_delay_s: int = 90
    ):
        from . import company_data  # local import keeps the price scheduler importable on its own

        self.cd = company_data
        self.db_path, self.client_factory, self.symbols = db_path, client_factory, symbols or None
        self.poll_minutes = max(5, int(poll_minutes))
        self.hour, self.minute = (int(x) for x in refresh_at.split(":"))
        self.startup_delay_s = startup_delay_s
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.next_poll: datetime | None = None
        self.next_refresh: datetime | None = None

    def _working_hours(self, now: datetime) -> bool:
        return now.weekday() in (6, 0, 1, 2, 3) and 9 <= now.hour < 18  # Sunday..Thursday

    def _next_poll(self, now: datetime) -> datetime:
        return now + timedelta(minutes=self.poll_minutes if self._working_hours(now) else self.OFF_HOURS_POLL_MINUTES)

    def _next_refresh(self, now: datetime) -> datetime:
        run = now.replace(hour=self.hour, minute=self.minute, second=0, microsecond=0)
        return run if run > now else run + timedelta(days=1)

    def poll(self) -> dict:
        conn = get_connection(self.db_path)
        try:
            return self.cd.poll_latest(conn, self.client_factory())
        except Exception:
            log.exception("news poll crashed")
            return {"status": "failed"}
        finally:
            conn.close()

    def refresh(self) -> dict:
        conn = get_connection(self.db_path)
        try:
            return self.cd.refresh_companies(conn, self.client_factory(), self.symbols)
        except Exception:
            log.exception("company refresh crashed")
            return {"status": "failed"}
        finally:
            conn.close()

    def _loop(self) -> None:
        if self._stop.wait(self.startup_delay_s):
            return
        self.poll()
        self.refresh()  # incremental: only companies not read in the last 20 hours
        now = datetime.now(updater.DHAKA)
        self.next_poll, self.next_refresh = self._next_poll(now), self._next_refresh(now)
        while not self._stop.is_set():
            log.info(
                "next news poll at %s, next company refresh at %s",
                self.next_poll.strftime("%H:%M"),
                self.next_refresh.isoformat(timespec="minutes"),
            )
            wake = min(self.next_poll, self.next_refresh)
            if self._stop.wait(max(1.0, (wake - datetime.now(updater.DHAKA)).total_seconds())):
                return
            now = datetime.now(updater.DHAKA)
            if now >= self.next_refresh:
                self.refresh()
                self.next_refresh = self._next_refresh(datetime.now(updater.DHAKA))
            if now >= self.next_poll:
                self.poll()
                self.next_poll = self._next_poll(datetime.now(updater.DHAKA))

    def schedule(self) -> dict:
        fmt = lambda d: d.isoformat(timespec="minutes") if d else None  # noqa: E731
        return {
            "poll_minutes": self.poll_minutes,
            "refresh_at": f"{self.hour:02d}:{self.minute:02d}",
            "next_poll": fmt(self.next_poll),
            "next_refresh": fmt(self.next_refresh),
        }

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="dse-news-updater", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
