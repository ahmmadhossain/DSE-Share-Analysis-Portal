"""Give freed memory back to the operating system after a big job (CSV import, market scan, model training).

CPython and pandas free their objects, but glibc keeps the pages in its arenas, so a process that once peaked at
300 MB keeps reporting ~300 MB. On a small host (512 MB - 1 GB) that leftover is what pushes the next job over
the limit. malloc_trim(0) hands the unused pages back; it is a no-op where glibc is not available."""

from __future__ import annotations

import ctypes
import ctypes.util
import gc
import threading

# Memory-heavy jobs (full-market scan, model training) take turns when they share a process (the all-in-one image
# embeds the model service in the backend), so their peaks never add up. Separate processes are unaffected.
HEAVY_JOB_LOCK = threading.Lock()

try:
    _libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6")
    _trim = _libc.malloc_trim
except (OSError, AttributeError):  # not glibc (macOS, Windows, musl)
    _trim = None


def release_memory() -> None:
    gc.collect()
    if _trim is not None:
        try:
            _trim(0)
        except Exception:  # never let housekeeping break a request
            pass
