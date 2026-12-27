.PHONY: init up down token check web-test images
init:
	python3 infra/init.py

images:
	docker pull python:3.12-slim
	docker pull mcr.microsoft.com/playwright:v1.56.1-noble
	docker build -f infra/agent.Dockerfile -t aa-agent:local .
	docker compose build api web

.PHONY: migrate
migrate:
	docker compose up -d --wait db
	docker compose exec -T db psql -X -v ON_ERROR_STOP=1 -U migration_owner -d automation -f /opt/aa-database/migrate.sql

up: init images
	$(MAKE) migrate
	docker compose up -d --wait --pull missing

down:
	docker compose down

OWNER ?= local
token:
	docker compose exec -T api python -m apps.api.token "$(OWNER)"

check:
	uv run --script contracts/verify.py
	uv run pytest -q

web-test:
	cd apps/web && npm ci && npm test && npm run build

.PHONY: integration
integration: init images
	sh infra/check.sh

.PHONY: check-migrations check-session
check-migrations:
	sh infra/check-migrations.sh

check-session:
	sh infra/check-session.sh

.PHONY: login-demo
login-demo:
	sh infra/login-demo.sh
