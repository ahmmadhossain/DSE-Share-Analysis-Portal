"""Dependency-free load test (stdlib only). Usage:
    python loadtest/run_loadtest.py --url http://localhost:8000 --users 10 --duration 30
Each virtual user loops over a realistic request mix and records latency; results go to docs/LOAD_TEST_RESULTS.md."""

import argparse
import json
import statistics
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

MIX = [
    ("GET", "/health", None),
    ("GET", "/api/v1/tickers", None),
    ("GET", "/api/v1/analysis/GP?limit=120", None),
    ("GET", "/api/v1/analysis/SQURPHARMA?limit=120", None),
    ("GET", "/api/v1/signals", None),
    ("POST", "/api/v1/portfolio/plan", {"capital": 1000000, "max_holdings": 5}),
]


def worker(base, stop_at, results, lock):
    i = 0
    while time.time() < stop_at:
        method, path, body = MIX[i % len(MIX)]
        i += 1
        data = json.dumps(body).encode() if body else None
        req = urllib.request.Request(base + path, data=data, method=method, headers={"Content-Type": "application/json"})
        t = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                r.read()
                ok = r.status == 200
        except (urllib.error.URLError, TimeoutError, OSError):
            ok = False
        ms = (time.perf_counter() - t) * 1000
        with lock:
            results.append((path.split("?")[0], ms, ok))


def pct(vals, p):
    vals = sorted(vals)
    return vals[min(len(vals) - 1, int(len(vals) * p))]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--users", type=int, default=10)
    ap.add_argument("--duration", type=int, default=30)
    a = ap.parse_args()
    results, lock = [], threading.Lock()
    stop_at = time.time() + a.duration
    threads = [threading.Thread(target=worker, args=(a.url, stop_at, results, lock)) for _ in range(a.users)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    lines = [
        "# Load test results\n",
        f"Target `{a.url}` · {a.users} concurrent users · {a.duration}s · {len(results)} requests · "
        f"{len(results) / a.duration:.1f} req/s · errors {sum(1 for r in results if not r[2])}\n",
        "| Endpoint | Requests | p50 ms | p95 ms | p99 ms | Errors |",
        "|---|---|---|---|---|---|",
    ]
    for path in sorted({r[0] for r in results}):
        ms = [r[1] for r in results if r[0] == path]
        lines.append(
            f"| `{path}` | {len(ms)} | {statistics.median(ms):.0f} | {pct(ms, .95):.0f} | {pct(ms, .99):.0f} | {sum(1 for r in results if r[0] == path and not r[2])} |"
        )
    out = "\n".join(lines) + "\n"
    print(out)
    Path(__file__).resolve().parent.parent.joinpath("docs", "LOAD_TEST_RESULTS.md").write_text(out)


if __name__ == "__main__":
    main()
