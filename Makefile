PY ?= $(shell command -v python3.12 || command -v python3.11 || command -v python3)
VENV := .venv
BIN := $(VENV)/bin

.PHONY: install setup check dry run once search apply update live test docker-build docker-up docker-down pull-model clean

install: ## create venv, install deps + Chromium
	$(PY) -m venv $(VENV)
	$(BIN)/pip install -r requirements-dev.txt
	$(BIN)/playwright install chromium

setup: ## create config.yaml / .env from the examples (never overwrites)
	@test -f config/config.yaml || cp config/config.example.yaml config/config.yaml
	@test -f .env || cp .env.example .env
	@echo "Edit .env (credentials) and config/config.yaml, then: make check"

check: ## validate config + profile data
	$(BIN)/python -m app --check

dry: ## one full pass in DRY-RUN mode, headed browser
	$(BIN)/python -m app --once all --dry-run --headed --force

run: ## daemon (scheduler [+ API if enabled])
	$(BIN)/python -m app

once: ## one pass: make once KIND=search PROFILE=me
	$(BIN)/python -m app --once $(or $(KIND),all) $(if $(PROFILE),--profile $(PROFILE),)

update search apply: ## make update | search | apply  (single task, current dry_run setting)
	$(BIN)/python -m app --once $@ --force

live: ## one pass that REALLY applies (be sure first!)
	$(BIN)/python -m app --once all --live --force

test:
	$(BIN)/python -m pytest

docker-build:
	docker compose build

docker-up:
	docker compose up -d --build

docker-down:
	docker compose down

pull-model:
	./scripts/pull_model.sh $(MODEL)

clean:
	rm -rf $(VENV) .pytest_cache **/__pycache__
