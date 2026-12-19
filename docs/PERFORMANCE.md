# Performance and capacity

How the portal serves several hundred visitors at once, what each setting does, and the measured numbers.

## What the API does to stay fast

| Change | Where | Why it matters |
|---|---|---|
| GET requests never write | `deps.get_conn` (`PRAGMA query_only`), `analysis.fetch_bars` | Weekly/Monthly bars are built in memory and signals are stored only by the background scan, so readers never queue for SQLite's single write lock ("database is locked"). |
| One full-market signal scan per data version | `analysis.scan`, table `signal_scans` | The signals page and every portfolio plan reuse one scan, whatever capital or position limits are typed in (they only size positions). The job leader stores it after each DSE update and at start-up, so the other worker processes read it instead of re-analysing ~400 shares. |
| Response cache | `app/http_cache.py` | The encoded answers of the read-only market endpoints (analysis, chart, price board, overview, sectors, signals, tickers...) are kept per worker, keyed by URL and data version. A repeated question costs a dictionary lookup. A new DSE update, import or retrained model makes old entries unreachable at once, in every worker. |
| Single-flight | `services/result_cache.py`, `market.snapshot`, `data_summary.cached` | When many visitors ask the same uncached question together, one thread computes it and the others wait for that answer instead of each computing it. |
| One packed read per price history | `repository.fetch_ohlcv` | SQLite returns a share's ~6,000 bars as one JSON row. Python's sqlite3 releases the GIL around every row it reads; under load each release had to wait for the GIL again, and one share's history took seconds. |
| Model called in-process | `ml_client.LocalModelClient` | In the all-in-one image the API used to call its own `/_model` over HTTP for every share, which timed out behind queued visitor requests and silently dropped the AI part of the signal. |
| Several worker processes | `deploy/start-all.sh` (`API_WORKERS`) | Python runs one thread at a time per process; four processes use four cores. One worker (the job leader, chosen with a file lock) runs the background jobs; all serve requests. |
| Load shedding | `app/load_shedding.py` | Per worker, `MAX_CONCURRENT_REQUESTS` run at once and `MAX_QUEUED_REQUESTS` wait at most `QUEUE_TIMEOUT_S`; the rest get `503` + `Retry-After` at once. Before, a burst queued thousands of requests whose visitors had left, and the API stayed unresponsive for over ten minutes. |

## What the proxy and the UI do

| Change | Where | Why it matters |
|---|---|---|
| nginx in front of the portal | `docker-compose.oracle.yml` (service `proxy`), `deploy/nginx/` | gzip (the main JavaScript bundle goes from 494 KB to 153 KB), 30-day browser caching of Streamlit's content-hashed static files, per-IP request and connection limits, a cap on live sessions, and a bilingual "busy" page. Same public port as before (8501). |
| Several Streamlit processes | `deploy/start-all.sh` (`UI_PROCESSES`), nginx `hash $remote_addr` | One Streamlit process runs every visitor's page on about one CPU core. Up to four run side by side; each visitor IP stays on one process, so a page's websocket and its uploads reach the same process. |
| Shared market answers in the UI | `frontend/api.py` (`market_get`, `data_status`) | Market overview, sectors and the price board are fetched once per data version for all visitors; the sidebar's data status is shared for 10 seconds. |
| Pooled connections, one retry when busy | `frontend/api.py` | The UI reuses connections to the API and retries a `503` once after `Retry-After` (at most 3 s), then shows "The portal is very busy right now". |

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `API_WORKERS` | automatic: one per CPU, at most 4, ~350 MB each | API worker processes. `1` on a 1 GB VM. |
| `UI_PROCESSES` | automatic: one per CPU, at most 4, ~250 MB each after the API's share | Streamlit processes on ports 8501-8504. |
| `MAX_CONCURRENT_REQUESTS` | 8 | Requests one API worker runs at once. Analyses are CPU-bound; more threads only add contention. |
| `MAX_QUEUED_REQUESTS` | 200 | Requests that may wait for a slot, per worker. |
| `QUEUE_TIMEOUT_S` | 10 | Longest wait for a slot before `503`. |
| `RESPONSE_CACHE_MB` | 64 | Response cache per API worker; `0` turns it off. |
| `SCAN_WAIT_S` | 20 | How long a visitor waits for a full-market scan that another request is computing, before `503` + `Retry-After`. |
| `PROXY_RATE_PER_IP`, `PROXY_BURST_PER_IP` | 20 r/s, 60 | nginx request rate per visitor IP. |
| `PROXY_CONN_PER_IP` | 30 | Open connections per IP (several tabs, an office behind one NAT). |
| `PROXY_MAX_SESSIONS` | 600 | Live sessions (open tabs) before new ones are refused; the page retries by itself. |

Behind another proxy (Cloudflare, Caddy) every visitor arrives from the same address: raise `PROXY_RATE_PER_IP` and
`PROXY_CONN_PER_IP`, and expect all visitors on one Streamlit process unless that proxy passes the real address.

## Measured

Local copy of the portal (real DSE data, 1.38 M daily rows, 415 active shares) on a 4-core, 15 GB Linux machine; the
load generator ran on the same machine. Never against the live server. Each stage: 60 s, every virtual visitor sends a
request, waits 1-3 s, repeats. Error = timeout (30 s), refused connection, 5xx or 429. Tool: `loadtest/capacity_test.py`.

### API, 20 popular shares (most answers cacheable)

| Visitors | Before: p95 / errors | Read-only GETs only | + caching, precomputed signals, load shedding (1 worker) | + 4 workers |
|---:|---|---|---|---|
| 5 | 30.0 s / 5.5 % | 30.6 s / 11 % | 0.39 s / 0 % | 0.22 s / 0 % |
| 20 | 30.7 s / 34 % | 30.9 s / 29 % | 0.03 s / 0 % | 0.20 s / 0 % |
| 100 | 30.9 s / 85 % | 31.0 s / 86 % | 0.02 s / 0 % | 0.02 s / 0 % |
| 500 | 31.0 s / 100 % | 31.0 s / 100 % | 0.42 s / 0 % | 0.03 s / 0 % |

Throughput at 500 visitors: 14 requests/s before (all timing out), 224 with one worker, 234 with four.

### API, visitors spread over all 415 shares (`--wide`, mostly uncached analyses)

| Visitors | 1 worker, before the packed read | 4 workers, packed read, 8 requests per worker |
|---:|---|---|
| 5 | 0.38 s / 0 % | 0.22 s / 0 % |
| 20 | 18.2 s / 0.5 % | 1.24 s / 0 % |
| 100 | 30.4 s / 51 % | 0.81 s / 0 % |
| 500 | 10.1 s / 90 % (shed with 503) | 5.4 s / 0 % |

At 500 visitors on all shares the four cores are saturated (350 % CPU): every answer arrives, but slower.

### Web UI (Streamlit page runs, all pages at random)

p95 of a full page run (API with 4 workers in every column). No errors in any run.

| Sessions | Before (1 process) | UI caching, no forced GC (1 process) | + 3 processes behind nginx |
|---:|---|---|---|
| 5 | 0.41 s | 1.32 s | 0.07 s |
| 20 | 3.7 s | 1.36 s | 0.07 s |
| 50 | 9.0 s | 2.7 s | 0.11 s |
| 100 | 21.3 s | 4.2 s | 0.30 s |
| 200 | – | – | 2.8 s |

Page runs per second at 100 sessions: 5.1 before, 19.8 with one process, 47 with three. The biggest single win was
turning off Streamlit's forced garbage collection after every page run (`runner.postScriptGC`), which took about
two thirds of a busy process's time.

These sessions re-run a page every 1-3 s, far more often than people read. With 500 open tabs that each re-run a
page every 10-20 s, the three UI processes on this 4-core machine (shared with the 4 API workers, nginx and the load
generator) answered every page, but slowly: p50 5.5 s, p95 46 s, about 19 page runs per second.

## Limits and next steps

- Streamlit is now the limit: every page run costs CPU in a Streamlit process, and a process slows down as more
  tabs stay open on it. 200 busy sessions stay under 3 s; 500 open tabs need more CPU than this 4-core test machine
  had to spare (a VM with more cores and `UI_PROCESSES` raised, or fewer page re-runs per visit).
- Analyses of shares nobody opened yet still cost ~0.2 s of CPU each. Precomputing the default analysis of every
  share after the daily update would make even the all-shares mix a cache hit.
- Each API worker keeps its own response cache, so a question is computed once per worker (at most four times).
