"""Capacity test for the API (docs/PERFORMANCE.md): N virtual visitors, each sends a request from a mix that mirrors
the UI pages, waits 1-3 s, and repeats, for `--seconds` per stage. Needs aiohttp (pip install aiohttp).

    python loadtest/capacity_test.py --url http://127.0.0.1:8000 --users 5,20,100,500 --seconds 60 --out result.json
    # --wide: visitors pick from every active share instead of 20 popular ones (far fewer cache hits)
    # --pid:  the uvicorn process to sample for CPU and memory (its workers are included)

Errors are timeouts (30 s), refused connections, 5xx and 429. Run it against a local copy only."""

import argparse
import asyncio
import json
import os
import random
import time

import aiohttp

SYMS = [
    "GP",
    "SQURPHARMA",
    "BRACBANK",
    "BATBC",
    "BEXIMCO",
    "RENATA",
    "LHBL",
    "WALTONHIL",
    "ROBI",
    "OLYMPIC",
    "BXPHARMA",
    "ACI",
    "UPGDCL",
    "CITYBANK",
    "BSRMLTD",
    "ISLAMIBANK",
    "KPCL",
    "MJLBD",
    "POWERGRID",
    "SUMITPOWER",
]
CAPITALS = [100000, 250000, 500000, 1000000, 2000000, 5000000]
MIX = [
    (8, "GET", "/health", None),
    (10, "GET", "/api/v1/tickers", None),
    (6, "GET", "/api/v1/data/status", None),
    (20, "GET", "/api/v1/analysis/{s}?limit=120", None),
    (10, "GET", "/api/v1/chart/{s}", None),
    (8, "GET", "/api/v1/ohlcv/{s}", None),
    (5, "GET", "/api/v1/stats/{s}", None),
    (4, "GET", "/api/v1/seasonality/{s}", None),
    (8, "GET", "/api/v1/signals", None),
    (6, "GET", "/api/v1/market/price-board", None),
    (5, "GET", "/api/v1/market/overview", None),
    (4, "GET", "/api/v1/market/sectors", None),
    (4, "POST", "/api/v1/screener", {"min_price": 10}),
    (3, "POST", "/api/v1/portfolio/plan", "capital"),
]
POP = [m for m in MIX for _ in range(m[0])]


def pct(v, p):
    v = sorted(v)
    return round(v[min(len(v) - 1, int(len(v) * p))], 1) if v else None


def proc_tree(pid):
    out, todo = [], [pid]
    while todo:
        p = todo.pop()
        out.append(p)
        try:
            for t in os.listdir(f"/proc/{p}/task"):
                todo += [int(c) for c in open(f"/proc/{p}/task/{t}/children").read().split()]
        except OSError:
            pass
    return out


def cpu_rss(pid):
    tot = rss = 0
    for p in proc_tree(pid):
        try:
            st = open(f"/proc/{p}/stat").read().rsplit(")", 1)[1].split()
            tot += int(st[11]) + int(st[12])
            rss += int(st[21]) * os.sysconf("SC_PAGE_SIZE")
        except (OSError, IndexError):
            pass
    return tot, rss


async def sampler(pid, stop, out):
    hz = os.sysconf("SC_CLK_TCK")
    last, t = cpu_rss(pid)[0], time.time()
    while not stop.is_set():
        await asyncio.sleep(1)
        c, rss = cpu_rss(pid)
        now = time.time()
        out.append(((c - last) / hz / (now - t) * 100, rss / 2**20))
        last, t = c, now


async def user(session, base, stop_at, res, think, timeout):
    rnd = random.Random()
    await asyncio.sleep(rnd.uniform(0, think[1]))  # ramp: spread the first requests
    while time.time() < stop_at:
        _, method, path, body = rnd.choice(POP)
        path = path.replace("{s}", rnd.choice(SYMS))
        if body == "capital":
            body = {"capital": rnd.choice(CAPITALS), "max_holdings": rnd.choice([5, 10])}
        t = time.perf_counter()
        code = 0
        try:
            async with session.request(method, base + path, json=body, timeout=aiohttp.ClientTimeout(total=timeout)) as r:
                await r.read()
                code = r.status
        except TimeoutError:
            code = -1
        except aiohttp.ClientError:
            code = -2
        ms = (time.perf_counter() - t) * 1000
        ep = path.split("?")[0]
        parts = ep.split("/")
        if len(parts) == 5 and parts[3] in ("analysis", "chart", "ohlcv", "stats", "seasonality"):
            ep = "/".join(parts[:4] + ["{symbol}"])
        res.append((ep, ms, code))
        await asyncio.sleep(rnd.uniform(*think))


async def stage(base, users, seconds, pid, think, timeout):
    res, samples, stop = [], [], asyncio.Event()
    conn = aiohttp.TCPConnector(limit=0)
    async with aiohttp.ClientSession(connector=conn) as session:
        st = asyncio.create_task(sampler(pid, stop, samples)) if pid else None
        stop_at = time.time() + seconds
        t0 = time.time()
        tasks = [asyncio.create_task(user(session, base, stop_at, res, think, timeout)) for _ in range(users)]
        done, pending = await asyncio.wait(tasks, timeout=seconds + timeout + think[1] + 15)
        for t in pending:  # watchdog: never let one stuck connection hang the run
            t.cancel()
        if pending:
            print(f"watchdog cancelled {len(pending)} users", flush=True)
        wall = time.time() - t0
        stop.set()
        if st:
            await st
    ok = [m for _, m, c in res if 200 <= c < 500 and c != 429]
    lat = [m for _, m, c in res]
    errs = [c for _, _, c in res if not (200 <= c < 500) or c == 429]
    codes = {}
    for _, _, c in res:
        codes[str(c)] = codes.get(str(c), 0) + 1
    eps = {}
    for ep in sorted({e for e, _, _ in res}):
        v = [(m, c) for e, m, c in res if e == ep]
        eps[ep] = {
            "n": len(v),
            "p50": pct([m for m, _ in v], 0.5),
            "p95": pct([m for m, _ in v], 0.95),
            "errors": sum(1 for _, c in v if not (200 <= c < 500) or c == 429),
        }
    return {
        "users": users,
        "seconds": round(wall, 1),
        "requests": len(res),
        "rps": round(len(res) / wall, 1),
        "error_rate_pct": round(100 * len(errs) / max(1, len(res)), 2),
        "codes": codes,
        "p50": pct(lat, 0.5),
        "p95": pct(lat, 0.95),
        "p99": pct(lat, 0.99),
        "p95_ok": pct(ok, 0.95),
        "cpu_avg": round(sum(s[0] for s in samples) / len(samples), 0) if samples else None,
        "rss_max_mb": round(max(s[1] for s in samples), 0) if samples else None,
        "endpoints": eps,
    }


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    ap.add_argument("--users", default="5,20,100,500")
    ap.add_argument("--seconds", type=int, default=60)
    ap.add_argument("--pid", type=int)
    ap.add_argument("--think", default="1,3")
    ap.add_argument("--timeout", type=float, default=30)
    ap.add_argument("--out", required=True)
    ap.add_argument("--wide", action="store_true", help="pick shares from every active ticker, not 20 popular ones")
    a = ap.parse_args()
    if a.wide:
        import urllib.request

        with urllib.request.urlopen(a.url.rstrip("/") + "/api/v1/tickers", timeout=120) as r:
            SYMS[:] = [t["symbol"] for t in json.load(r)["tickers"]]
        print(f"wide mix: {len(SYMS)} shares", flush=True)
    think = tuple(float(x) for x in a.think.split(","))
    out = []
    for n in [int(x) for x in a.users.split(",")]:
        r = await stage(a.url.rstrip("/"), n, a.seconds, a.pid, think, a.timeout)
        print(json.dumps({k: v for k, v in r.items() if k != "endpoints"}), flush=True)
        out.append(r)
        json.dump(out, open(a.out, "w"), indent=1)
        await asyncio.sleep(5)


asyncio.run(main())
