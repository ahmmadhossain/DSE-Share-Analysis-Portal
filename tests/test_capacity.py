"""Capacity features: load shedding, the response cache, and the cross-process job lock."""

import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import http_cache
from app.load_shedding import LoadShedder
from dse_core import proc_lock


class LoadSheddingTests(unittest.TestCase):
    def _app(self, shedder):
        app = FastAPI()
        gate = threading.Event()

        @app.get("/slow")
        def slow():
            gate.wait(5)
            return {"ok": True}

        @app.get("/health")
        def health():
            return {"ok": True}

        app.middleware("http")(shedder)
        return app, gate

    def test_sheds_beyond_slots_and_queue_but_not_health(self):
        shedder = LoadShedder(max_concurrent=1, max_queued=1, queue_timeout_s=5, exempt=frozenset({"/health"}))
        app, gate = self._app(shedder)
        codes = []
        with TestClient(app) as client:
            threads = [threading.Thread(target=lambda: codes.append(client.get("/slow").status_code)) for _ in range(2)]
            for t in threads:
                t.start()
            time.sleep(0.5)  # one running, one queued
            third = client.get("/slow")
            self.assertEqual(third.status_code, 503)
            self.assertEqual(third.headers["retry-after"], "5")
            self.assertEqual(client.get("/health").status_code, 200)
            gate.set()
            for t in threads:
                t.join()
        self.assertEqual(sorted(codes), [200, 200])
        self.assertEqual(shedder.stats()["shed"], 1)

    def test_queue_wait_times_out(self):
        shedder = LoadShedder(max_concurrent=1, max_queued=10, queue_timeout_s=0.2)
        app, gate = self._app(shedder)
        with TestClient(app) as client:
            t = threading.Thread(target=lambda: client.get("/slow"))
            t.start()
            time.sleep(0.3)
            self.assertEqual(client.get("/slow").status_code, 503)
            gate.set()
            t.join()


class ResponseCacheTests(unittest.TestCase):
    def test_lru_by_size(self):
        c = http_cache.ResponseCache(max_bytes=800)
        for i in range(10):
            c.put(("k", i), 200, [], b"x" * 90)
        self.assertLessEqual(c.size, 800)
        self.assertIsNone(c.get(("k", 0)))
        self.assertIsNotNone(c.get(("k", 9)))
        c.put(("big",), 200, [], b"x" * 200)  # over 1/8 of the budget: not kept
        self.assertIsNone(c.get(("big",)))

    def test_serves_repeats_from_cache_until_the_data_changes(self):
        calls, version = [], ["v1"]
        app = FastAPI()

        @app.get("/api/v1/market/overview")
        def overview():
            calls.append(1)
            return {"n": len(calls)}

        @app.get("/api/v1/data/status")
        def status():
            calls.append(1)
            return {"n": len(calls)}

        app.middleware("http")(http_cache.serve)
        real = http_cache.data_version
        http_cache.data_version = lambda request: version[0]
        http_cache.CACHE.clear()
        try:
            with TestClient(app) as client:
                a = client.get("/api/v1/market/overview")
                b = client.get("/api/v1/market/overview")
                self.assertEqual((a.headers["x-cache"], b.headers["x-cache"]), ("miss", "hit"))
                self.assertEqual(a.json(), b.json())
                version[0] = "v2"  # e.g. a DSE update finished
                self.assertEqual(client.get("/api/v1/market/overview").json(), {"n": 2})
                client.get("/api/v1/data/status")
                client.get("/api/v1/data/status")  # not cacheable: runs every time
                self.assertEqual(len(calls), 4)
        finally:
            http_cache.data_version = real
            http_cache.CACHE.clear()


HOLD = """
import sys, time
sys.path.insert(0, sys.argv[2])
from dse_core.proc_lock import ProcessLock
lock = ProcessLock(sys.argv[1])
print("got" if lock.try_acquire() else "busy", flush=True)
time.sleep(float(sys.argv[3]))
"""


@unittest.skipIf(os.name == "nt", "advisory file locks are POSIX only")
class ProcessLockTests(unittest.TestCase):
    def test_only_one_process_holds_the_lock_and_it_is_freed_on_exit(self):
        path = os.path.join(tempfile.mkdtemp(), "x.db.jobs.lock")
        core = os.path.join(os.path.dirname(__file__), "..", "core")
        holder = subprocess.Popen([sys.executable, "-c", HOLD, path, core, "1.5"], stdout=subprocess.PIPE, text=True)
        self.assertEqual(holder.stdout.readline().strip(), "got")
        mine = proc_lock.ProcessLock(path)
        self.assertTrue(mine.held_elsewhere())
        self.assertFalse(mine.try_acquire())
        holder.wait()
        self.assertTrue(mine.try_acquire())  # released by the kernel when the holder exited
        self.assertTrue(mine.try_acquire())  # re-entrant within the process
        mine.release()

    def test_in_memory_database_needs_no_lock(self):
        lock = proc_lock.for_database(":memory:", "jobs")
        self.assertTrue(lock.try_acquire())
        self.assertFalse(lock.held_elsewhere())


if __name__ == "__main__":
    unittest.main()
