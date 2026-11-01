# Developer and demo commands. Every target operates on synthetic demo resources only.
COMPOSE = docker compose --env-file .env.local

.PHONY: install init-local up down status bootstrap setup-indices seed fixtures-check test test-es lint secrets-scan reset-demo web assess eval-baseline

install:            ## Install pinned dependencies (uv.lock)
	uv sync --all-extras

init-local:         ## Generate random local-stack secrets into .env.local (never overwrites)
	uv run python scripts/init_local_env.py

up:                 ## Start local Elasticsearch + Kibana
	$(COMPOSE) up -d --wait

down:               ## Stop the local stack (keeps volumes)
	$(COMPOSE) down

status:             ## Check Elasticsearch connectivity, version and licence as the app identity
	uv run ehr es-check

bootstrap:          ## Local only: create the least-privilege app role and API key (uses elastic superuser)
	uv run ehr bootstrap-local

setup-indices:      ## Install versioned index templates, indices, aliases and data stream
	uv run ehr setup-indices

seed:               ## Load synthetic fixtures (validated first)
	uv run ehr seed

fixtures-check:     ## Deterministic fixture checks: links, hashes, dates, coverage, planned contradictions
	uv run ehr fixtures-check

test:               ## Unit tests (no Elasticsearch needed)
	uv run pytest -m "not es"

test-es:            ## Integration tests against the configured Elasticsearch
	uv run pytest -m es

lint:
	uv run ruff check src tests scripts

secrets-scan:       ## gitleaks over the working tree (git-ignored files such as .env are excluded)
	docker run --rm -v "$(CURDIR):/repo" -w /repo ghcr.io/gitleaks/gitleaks:v8.30.1 git --no-banner --redact -v .

web:                ## Local web UI + JSON API on http://127.0.0.1:8000 (API docs at /api/docs)
	uv run uvicorn elastic_handover.web.app:app --host 127.0.0.1 --port 8000

assess:             ## Baseline assessment from the CLI, e.g. make assess ENG=ENG-HALV-001 AS=u-ada
	uv run ehr assess $(ENG) --as $(AS)

eval-baseline:      ## Frozen-scenario baseline evaluation (MODELS=..., REPS=3)
	uv run ehr eval-baseline --models $(or $(MODELS),claude-haiku-5-5) --reps $(or $(REPS),3)

reset-demo:         ## Delete ONLY ehr-* demo indices, aliases and data stream, then re-create and re-seed
	uv run ehr reset-demo --yes-delete-synthetic-demo-data
	uv run ehr setup-indices
	uv run ehr seed
