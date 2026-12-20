.PHONY: init up down token check web-test images
init:
	python3 infra/init.py

images:
	docker pull python:3.12-slim
	docker pull mcr.microsoft.com/playwright:v1.56.1-noble
	docker build -f infra/agent.Dockerfile -t aa-agent:local .
	docker compose build api web

up: init images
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
