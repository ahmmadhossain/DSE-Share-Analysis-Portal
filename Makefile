.DEFAULT_GOAL := help
.PHONY: help up down prod prod-down prod-logs test lint format import update status loadtest

help:      ## list the available targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-10s %s\n", $$1, $$2}'

up:        ## development stack: build and start frontend, backend and model service
	docker compose up --build -d
down:      ## stop the development stack
	docker compose down

prod:      ## production: single container on :8501 (docker-compose.oracle.yml)
	docker compose -f docker-compose.oracle.yml up -d --build
prod-down: ## stop the production container (data in ./data is kept)
	docker compose -f docker-compose.oracle.yml down
prod-logs: ## follow the production container logs
	docker logs -f dse-portal

test:      ## run the test suite (needs requirements-dev.txt)
	pytest -q
lint:      ## lint and check formatting
	ruff check . && ruff format --check .
format:    ## sort imports and format the code
	ruff check --fix . && ruff format .

import:    ## bulk-load ../dse_data.csv into data/dse.db (local, no Docker)
	python scripts/import_dse_csv.py
update:    ## fetch DSE days since the last stored date, up to today (local, no Docker)
	python scripts/update_dse_data.py
status:    ## show how current the local database is
	python scripts/update_dse_data.py --status
loadtest:  ## needs the stack running; writes docs/LOAD_TEST_RESULTS.md
	python loadtest/run_loadtest.py --url http://localhost:8000 --users 10 --duration 30
