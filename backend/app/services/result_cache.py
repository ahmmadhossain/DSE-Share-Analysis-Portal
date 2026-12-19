"""Small in-process caches for computed API answers.

Every cached answer is keyed by the data it was computed from (`analysis.data_key`), so a new DSE update, an import or
a corporate-action adjustment makes the old answers unreachable without any explicit invalidation; this matters when
several API worker processes run side by side and only one of them performed the write.

`get_or_compute` is single-flight: when 200 visitors open the same share at once, one thread runs the engine and the
other 199 wait for its answer instead of each running it again."""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Callable, Hashable
from typing import TypeVar

T = TypeVar("T")


class CacheBusy(RuntimeError):
    """Another request is still computing this answer and `wait_timeout` passed (the API answers 503 + Retry-After)."""


class ResultCache:
    def __init__(self, max_entries: int):
        self.max_entries = max_entries
        self._data: OrderedDict[Hashable, object] = OrderedDict()
        self._lock = threading.Lock()
        self._inflight: dict[Hashable, threading.Lock] = {}
        self.hits = self.misses = 0

    def get(self, key: Hashable):
        with self._lock:
            if key in self._data:
                self._data.move_to_end(key)
                self.hits += 1
                return self._data[key]
        return None

    def put(self, key: Hashable, value) -> None:
        with self._lock:
            self._data[key] = value
            self._data.move_to_end(key)
            while len(self._data) > self.max_entries:
                self._data.popitem(last=False)

    def get_or_compute(self, key: Hashable, compute: Callable[[], T], wait_timeout: float | None = None) -> T:
        hit = self.get(key)
        if hit is not None:
            return hit
        with self._lock:
            gate = self._inflight.setdefault(key, threading.Lock())
        # One computation per key; the others wait here and then read its result. With `wait_timeout` they give up
        # instead of holding a worker thread for a long computation (a cold full-market scan takes over a minute).
        if not gate.acquire(timeout=-1 if wait_timeout is None else wait_timeout):
            raise CacheBusy("this result is still being computed; try again shortly")
        try:
            hit = self.get(key)
            if hit is not None:
                return hit
            try:
                with self._lock:
                    self.misses += 1
                value = compute()  # exceptions propagate and are not cached
                self.put(key, value)
                return value
            finally:
                with self._lock:
                    self._inflight.pop(key, None)
        finally:
            gate.release()

    def clear(self) -> None:
        with self._lock:
            self._data.clear()

    def stats(self) -> dict:
        with self._lock:
            return {"entries": len(self._data), "max_entries": self.max_entries, "hits": self.hits, "misses": self.misses}
