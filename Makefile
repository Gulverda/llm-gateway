.PHONY: help up down logs seed test test-local lint migrate fresh loadtest smoke

help:          ## Show targets
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | sed 's/:.*##/\t/'

up:            ## Build and start db, api (:8000) and console (:5173)
	@test -f .env || (cp .env.example .env && echo "Created .env from .env.example: add KODIKROUTER_API_KEY")
	docker compose up --build

down:          ## Stop everything (data is kept)
	docker compose down

fresh:         ## Stop and delete the database volume
	docker compose down -v

logs:          ## Follow api logs (the first start prints the seeded credentials)
	docker compose logs -f api

seed:          ## Create the admin token and demo key if missing (idempotent)
	docker compose exec api python -m scripts.seed

migrate:       ## Apply database migrations
	docker compose exec api alembic upgrade head

test:          ## Run all backend tests in Docker (no real API calls)
	docker compose build api
	docker compose run --rm --no-deps -e PRICE_SYNC_ON_STARTUP=false api pytest -q

test-local:    ## Run backend tests with a local Python 3.11+
	cd backend && python -m venv .venv && .venv/bin/pip install -q -e ".[dev]" && .venv/bin/pytest -q

lint:          ## Lint backend and frontend
	docker compose run --rm --no-deps api ruff check app tests scripts alembic loadtest
	cd frontend && npm ci && npx oxlint src

LOADTEST_ARGS ?= --requests 2000 --concurrency 50

loadtest:      ## Load test a second gateway (:8001) against a fake upstream: no credit spent
	docker compose build api
	docker compose --profile loadtest up -d api-loadtest
	docker compose --profile loadtest run --rm loadtest \
	  python -m loadtest.run --url http://api-loadtest:8000 --create-key loadtest $(LOADTEST_ARGS)
	docker compose --profile loadtest rm -sf api-loadtest fake-upstream db-loadtest

smoke:         ## A few real requests through the running gateway (spends a little credit)
	docker compose exec api python -m loadtest.run --url http://localhost:8000 \
	  --create-key smoke --requests 6 --concurrency 2 --max-tokens 16 \
	  --model smart-chat,fast-chat --stream-ratio 0.5 --fail-on-errors
