"""Locks shared by the API worker processes (uvicorn --workers N) on one host.

A threading.Lock only covers one process. With several workers, background jobs (daily DSE update, signal scan,
news and ranking schedulers, model training) must still run once, so they take an advisory file lock next to the
database. The kernel releases it when the holder exits, even on a crash. Where fcntl is missing (Windows, which runs
one worker) every lock is granted."""

from __future__ import annotations

import os
import threading

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None


class ProcessLock:
    def __init__(self, path: str):
        self.path = path
        self._fd: int | None = None
        self._guard = threading.Lock()

    def try_acquire(self) -> bool:
        """Take the lock without waiting. True if this process holds it now (also when it already did)."""
        with self._guard:
            if self._fd is not None:
                return True
            if fcntl is None or not self.path:
                self._fd = -1
                return True
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                os.close(fd)
                return False
            self._fd = fd
            return True

    def acquire(self) -> None:
        """Wait for the lock (e.g. one worker at a time prepares the database at start-up)."""
        with self._guard:
            if self._fd is not None:
                return
            if fcntl is None or not self.path:
                self._fd = -1
                return
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
            fcntl.flock(fd, fcntl.LOCK_EX)
            self._fd = fd

    def release(self) -> None:
        with self._guard:
            if self._fd is None:
                return
            if self._fd >= 0:
                fcntl.flock(self._fd, fcntl.LOCK_UN)
                os.close(self._fd)
            self._fd = None

    @property
    def held(self) -> bool:
        return self._fd is not None

    def held_elsewhere(self) -> bool:
        """Whether another process holds the lock right now."""
        if self.held or fcntl is None or not self.path or not os.path.exists(self.path):
            return False
        if self.try_acquire():
            self.release()
            return False
        return True


def for_database(db_path: str, name: str) -> ProcessLock:
    """A lock file beside the database (`dse.db.<name>.lock`); none for an in-memory database."""
    return ProcessLock("" if not db_path or str(db_path) == ":memory:" else f"{db_path}.{name}.lock")
