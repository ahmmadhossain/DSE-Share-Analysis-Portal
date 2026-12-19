"""Load shedding for one API worker process.

At most `max_concurrent` requests run at once; up to `max_queued` more wait for a slot, each at most `queue_timeout_s`
seconds; everything beyond that is answered at once with 503 and Retry-After. Without it a burst of visitors queued
thousands of requests whose visitors had long given up, and the API stayed unresponsive for minutes afterwards; with it
the API keeps answering the requests it accepted quickly, and the UI shows a short "busy, try again" message."""

from __future__ import annotations

import asyncio

from starlette.requests import Request
from starlette.responses import JSONResponse


class LoadShedder:
    def __init__(self, max_concurrent: int, max_queued: int, queue_timeout_s: float, exempt: frozenset[str] = frozenset()):
        self.slots = asyncio.Semaphore(max_concurrent)
        self.max_queued, self.queue_timeout_s, self.exempt = max_queued, queue_timeout_s, exempt
        self.waiting = self.running = self.shed = 0

    def _busy(self, reason: str) -> JSONResponse:
        self.shed += 1
        return JSONResponse(
            {"detail": f"server busy ({reason}); try again in a few seconds"}, status_code=503, headers={"Retry-After": "5"}
        )

    async def __call__(self, request: Request, call_next):
        if request.url.path in self.exempt:
            return await call_next(request)
        if self.slots.locked():
            if self.waiting >= self.max_queued:
                return self._busy("queue full")
            self.waiting += 1
            try:
                await asyncio.wait_for(self.slots.acquire(), timeout=self.queue_timeout_s)
            except TimeoutError:
                return self._busy("waited too long")
            finally:
                self.waiting -= 1
        else:
            await self.slots.acquire()
        self.running += 1
        try:
            return await call_next(request)
        finally:
            self.running -= 1
            self.slots.release()

    def stats(self) -> dict:
        return {"running": self.running, "waiting": self.waiting, "shed": self.shed}
