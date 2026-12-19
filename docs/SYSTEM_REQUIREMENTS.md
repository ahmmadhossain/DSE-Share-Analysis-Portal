# System requirements estimate

## Measured (single run, 1 CPU core sandbox, demo data: 6 shares x 900 daily bars)

| Quantity | Value | How measured |
|---|---|---|
| Analysis of one share (all timeframes + persist) | ~0.15 s CPU | `run_analysis`, repeated |
| Scan of 6 shares | 0.87 s | `analysis.scan` |
| Response size of `/analysis/{symbol}` (250 bars) | ~40 KB | `json.dumps` |
| Process memory after analyses (pandas, numpy, engine) | ~80 MB RSS | `resource.getrusage` |
| Model training on 6 shares / ~5,000 rows (both targets, 4 folds + final) | ~1.3 s, peak ~166 MB RSS | `train()` |
| SQLite size, demo + all computed tables | ~4.3 MB | file size |

## Estimated (not measured) for a realistic deployment, ~350 DSE shares, ~10 years of daily bars

| Resource | Estimate | Basis |
|---|---|---|
| CPU | 1-2 vCPU | Analysis is CPU-bound and linear per share; a full scan ≈ 350 x 0.15 s ≈ 50 s on one core |
| RAM | 1 GB total (backend ~250 MB, model ~400 MB while training, frontend ~200 MB) | Scaled from measured numbers plus framework overhead |
| Disk | < 1 GB | ~0.9M daily bars plus indicator tables; measured ~0.8 KB/bar of computed rows |
| GPU | None | Gradient boosting on tabular features |

## Load test

Measured capacity (5 to 500 simultaneous visitors, before and after the performance work) is in
[PERFORMANCE.md](PERFORMANCE.md), with `loadtest/capacity_test.py`. The older single-mix script is still in
`loadtest/run_loadtest.py` and needs the stack running:
```bash
docker compose up --build -d
python loadtest/run_loadtest.py --url http://localhost:8000 --users 10 --duration 30
```
It writes `docs/LOAD_TEST_RESULTS.md` (requests/s, p50/p95/p99 per endpoint, errors). Run it on the machine you deploy to and quote those numbers here. Expect `/signals` and `/portfolio/plan` to dominate latency because they analyse every share; concurrent users share one SQLite file (WAL mode), so write-heavy loads are the first limit.
