# AI usage

> **Student: complete the two sections marked TODO before you submit.** This file must be true. The course requires you to explain every line of code you submit.

## Tools used
- Claude (Anthropic chat assistant, web app), used to draft the project scaffold and code in this repository.

## What I used them for
- Project structure: three services (frontend, backend API, model service), `docker-compose.yml`, Dockerfiles, GitHub Actions workflows.
- First drafts of: the SQLite schema, indicator/structure/Fibonacci/scoring/risk/portfolio modules in `core/dse_core/`, the walk-forward training and evaluation code in `model_service/`, the FastAPI routers, the Streamlit pages, the tests, the load-test script and the documentation.
- v2 real-data upgrade: the dse_data.csv importer and its cleaning rules, the DSE website day-end archive client, the incremental updater with corporate-action adjustment, the in-app scheduler, CLI/Task Scheduler scripts, the Data page refresh controls, and re-running the model evaluation on real data.
- Generating real example responses for `docs/API.md` and the tables in `docs/MODEL_EVALUATION.md` by running the code (not by writing numbers by hand).

## What I changed or wrote myself
- TODO: list what you rewrote, fixed or wrote without AI, and why. Examples to consider: parameter choices in `core/dse_core/config.py` that you tuned, a Trading Model you redesigned, bugs you found, the real DSE data you imported, your deployment setup.

## How I checked the output
- Automated: `pytest` (domain logic, no-look-ahead causality test, ML pipeline, service layer, API contract) and the CI smoke test that boots the full `docker compose` stack.
- Evaluation: walk-forward validation with a purge gap, compared against two baselines (see `docs/MODEL_EVALUATION.md`).
- TODO: add your own manual checks (for example, comparing indicator values with a charting site for 2-3 real DSE shares).
