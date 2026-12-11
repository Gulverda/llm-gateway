.PHONY: help up down logs seed test test-local lint migrate fresh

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
	docker compose run --rm --no-deps api ruff check app tests scripts alembic
	cd frontend && npm ci && npx oxlint src
