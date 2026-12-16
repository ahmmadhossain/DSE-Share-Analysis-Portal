# Development guide

How to run, test and change the portal locally, and how changes reach production.

## Prerequisites

- Python 3.12 (CI and the Docker images use 3.12)
- Docker with Compose v2, for the containerised stack
- Optional: `dse_data.csv` (the historical file) next to the repository folder, i.e. `../dse_data.csv`

## Run locally

**Docker (recommended).** Three services, the same code as production:

```bash
docker compose up --build        # or: make up
```

UI on <http://localhost:8501>, API docs on <http://localhost:8000/docs>. On first start the backend imports
`../dse_data.csv` (set `DSE_CSV_HOST_PATH` in `.env` to use another path), the model service trains on it, and the
backend fetches every DSE trading day since the end of the file.

**Single container, as in production.**

```bash
make prod                        # docker compose -f docker-compose.oracle.yml up -d --build
```

**Without Docker (Windows).**

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements-dev.txt -r frontend\requirements.txt
powershell -ExecutionPolicy Bypass -File scripts\run_local.ps1
```

Data goes to `data\dse.db`. Press **Retrain** on the Model page once the data is loaded.

## Tests and code style

```bash
pip install -r requirements-dev.txt -r frontend/requirements.txt
pytest -q                        # domain logic, no-look-ahead causality, ML pipeline, services, API contract
ruff check . && ruff format --check .   # or: make lint
make format                      # sort imports and format before committing
```

`tests/fixtures/dse_sample.csv` is a small slice of the real DSE file, so the suite runs offline in a few seconds.

## Code map

| Folder | Responsibility |
|---|---|
| `core/dse_core/` | Pure domain logic shared by backend and model service: indicators, market structure, Fibonacci, trading models, scoring, risk, portfolio, features, labels, and the SQLite layer (`db/`) |
| `backend/app/` | FastAPI app: `routers/api.py` (HTTP layer) over `services/` (analysis, data import, DSE updater, scheduler, persistence, model client) |
| `model_service/model_app/` | Training with walk-forward evaluation and the trust gate, prediction API |
| `frontend/` | Streamlit UI: `app.py` (analysis), `pages/` (signals and portfolio, data, model), `charts.py`, `api.py` (backend client) |
| `scripts/` | Command-line import/update tools and Windows helpers |
| `deploy/` | Production entrypoint (`start-all.sh`) and the Oracle Cloud installer |
| `loadtest/` | Load-test script for a running stack |

Tunable parameters live in `core/dse_core/config.py`. Change one at a time, retrain, and compare the walk-forward
results on the Model page before committing.

## CI/CD

- **`.github/workflows/ci.yml`** runs on every push and pull request: lint and format check, the test suite, then two
  Docker jobs that boot the development stack and the production image with the sample data and smoke-test the API
  and UI.
- **`.github/workflows/deploy.yml`** runs after CI succeeds on `main`: it connects to the Oracle Cloud VM over SSH,
  pulls `main`, rebuilds with `docker-compose.oracle.yml` and checks the live URL. It is skipped until the deploy
  secrets are set; see [ORACLE_DEPLOY.md](ORACLE_DEPLOY.md#continuous-deployment).

## Load test

With the stack running:

```bash
python loadtest/run_loadtest.py --url http://localhost:8000 --users 10 --duration 30
```

It writes `docs/LOAD_TEST_RESULTS.md` (requests/s and latency percentiles per endpoint).
