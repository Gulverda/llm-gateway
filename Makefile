.PHONY: up down logs seed test test-backend lint migrate

up:            ## Build and start everything
	docker compose up --build

down:
	docker compose down

logs:
	docker compose logs -f api

seed:          ## Create admin token + demo API key (prints them once)
	docker compose exec api python -m scripts.seed

migrate:
	docker compose exec api alembic upgrade head

test: test-backend   ## Run all tests (no real API calls)

test-backend:
	docker compose run --rm --no-deps -e DATABASE_URL=sqlite+aiosqlite:///:memory: api pytest -q

lint:
	docker compose run --rm --no-deps api ruff check app tests
