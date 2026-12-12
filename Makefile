MAKEFLAGS += --silent
.DEFAULT_GOAL := help

.PHONY: help init init-db init-db-samples ui api docker docker-healthcheck sync test clean validate

help:
	printf '%s\n' \
		'Getting started (requires uv and Python 3.12+):' \
		'  1. Define tables and optional sample data in openspec.yml.' \
		'  2. make init             Install dependencies and initialize the database.' \
		'     make init-db          Initialize the database only.' \
		'  3. make init-db-samples  Load sample data (optional).' \
		'  4. make ui               Start the UI; enter an OpenAI API key if prompted.' \
		'     make api              Start the API instead (set OPENAI_API_KEY first).' \
		'' \
		'Other commands: make test, make validate, make docker (optional).' \
		'  make clean         Delete the database and clean up Docker resources.'

init: sync

init init-db:
	uv run python -m src.cli init-db

sync:
	uv sync --inexact

validate:
	uv run python -c 'from openapi_spec_validator import validate; from src.schema import load_contract; validate(load_contract()); print("OpenAPI valid")'

ui api:
	uv run python -m src.cli $@

init-db-samples:
	uv run python -m src.cli load-samples

APP ?= app
OPTIONS ?= --build --remove-orphans #--force-recreate

docker:
	docker-compose up $(OPTIONS) -d

docker-healthcheck:
	docker inspect $(APP) --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}No healthcheck configured{{end}}'

test:
	PYTHONPATH=. uv run pytest tests

clean:
	@if [ -z "$${DATABASE_URL-mydatabase.db}" ]; then \
		printf '%s\n' 'DATABASE_URL is empty; refusing to remove the database.' >&2; \
		exit 1; \
	fi
	@if command -v docker-compose >/dev/null 2>&1; then \
		docker-compose down --remove-orphans -v --rmi local; \
	else \
		printf '%s\n' 'Docker Compose not installed; skipping Docker cleanup.'; \
	fi
	rm -f -- "$${DATABASE_URL-mydatabase.db}"

-include $(wildcard .env)
