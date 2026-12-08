# Slipcase developer commands (plan §4.3). This Makefile wraps real commands; it is not a
# runtime dependency.

SHELL := /bin/sh
.DEFAULT_GOAL := help
.PHONY: help dev dev-backend dev-frontend lint lint-backend lint-frontend lint-cli lint-rust lint-shell test \
        test-backend test-frontend test-cli test-rust test-e2e api-schema api-schema-check agent-tools agent-tools-check migrate \
        seed-demo build build-host-cli backup restore-test smoke check-assets licenses notices audit test-scripts \
        image-scan notices-check gate build-multiarch ci ci-full perf install-e2e \
        website-dev website-build website-test website-check

DEV_DATA ?= $(CURDIR)/.dev-data
IMAGE    ?= slipcase:dev
VERSION  ?= 1.0.0-rc.3
REVISION ?= $(shell git rev-parse --short HEAD 2>/dev/null || echo unknown)
TS       := $(shell date -u +%Y%m%dT%H%M%SZ)

# Dev server env: data under .dev-data.
DEV_ENV = DATA_DIR=$(DEV_DATA)/data BACKUP_DIR=$(DEV_DATA)/backups

help: ## List targets
	@awk 'BEGIN{FS=":.*## "} /^[a-zA-Z0-9_-]+:.*## /{printf "  %-16s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

dev: ## Run backend (python -m slipcase) and Vite dev server together
	@mkdir -p $(DEV_DATA)/data $(DEV_DATA)/backups
	@$(MAKE) -j2 --no-print-directory dev-backend dev-frontend

dev-backend:
	cd backend && $(DEV_ENV) PORT=8080 uv run python -m slipcase

dev-frontend:
	cd frontend && pnpm install --frozen-lockfile && pnpm dev

lint: lint-backend lint-frontend lint-cli lint-rust lint-shell ## Lint and type-check all projects and shell scripts

lint-backend:
	cd backend && uv sync --locked --quiet && uv run ruff check . && uv run ruff format --check . && uv run mypy

lint-frontend:
	cd frontend && pnpm lint && pnpm typecheck

lint-cli:
	cd clients/slipcasectl && uv sync --locked --quiet && uv run ruff check . && uv run ruff format --check . && uv run mypy slipcasectl

lint-rust: ## rustfmt and Clippy for the host CLI
	cd ops/slipcase && cargo fmt --check && cargo clippy --all-targets -- -D warnings

lint-shell: ## sh -n (and dash -n) on install.sh and the shell scripts; shellcheck when installed
	sh scripts/lint_shell.sh

test: test-backend test-frontend test-cli test-rust test-scripts ## Unit and integration tests (all projects)

test-backend: ## pytest for backend/
	cd backend && uv sync --locked --quiet && uv run pytest

test-frontend: ## Vitest for frontend/
	cd frontend && pnpm test

test-cli: ## pytest for clients/slipcasectl
	cd clients/slipcasectl && uv sync --locked --quiet && uv run pytest

test-rust: ## Cargo tests for the host CLI
	cd ops/slipcase && cargo test

test-e2e: ## Playwright browser suite: real backend + built frontend in Chromium, Firefox and WebKit
	cd frontend && pnpm install --frozen-lockfile && pnpm exec playwright install chromium firefox webkit && pnpm build && pnpm e2e

api-schema: ## Regenerate backend/openapi.json and frontend TS types
	cd backend && uv run python -m slipcase.openapi_snapshot
	cd frontend && pnpm api:types
	$(MAKE) agent-tools

api-schema-check: ## Fail if the OpenAPI snapshot or generated types drifted
	cd backend && uv run python -m slipcase.openapi_snapshot --check
	cd frontend && pnpm api:types && git diff --exit-code -- .
	$(MAKE) agent-tools-check

agent-tools: ## Regenerate docs/agent-tools.json (the MCP tools/list schemas)
	cd backend && uv run python ../scripts/agent_tools_snapshot.py

agent-tools-check: ## Fail if docs/agent-tools.json drifted from the live tools/list
	cd backend && uv run python ../scripts/agent_tools_snapshot.py --check

migrate: ## Alembic upgrade to current on the dev database
	@mkdir -p $(DEV_DATA)/data
	cd backend && $(DEV_ENV) uv run slipcase-admin migrate

seed-demo: migrate ## Load the fictional demo catalog into the dev DB (refuses a non-empty one)
	cd backend && $(DEV_ENV) uv run python -m tests.seed_demo

build: ## Build the production image from source (IMAGE=slipcase:dev)
	docker build --build-arg VERSION=$(VERSION) --build-arg REVISION=$(REVISION) -t $(IMAGE) .

build-host-cli: ## Build the host CLI for the current platform
	cd ops/slipcase && cargo build --release

backup: ## Full backup archive of the dev instance into .dev-data/backups (M8-02)
	@mkdir -p $(DEV_DATA)/data $(DEV_DATA)/backups
	cd backend && $(DEV_ENV) uv run slipcase-admin backup

restore-test: ## Restore drill: newest archive (or ARCHIVE=path) into a disposable data dir (M8-03)
	BACKUP_DIR=$(DEV_DATA)/backups sh scripts/restore_drill.sh $(ARCHIVE)

check-assets: ## Build the SPA and fail on third-party resource URLs in dist/ (R1-18)
	cd frontend && pnpm install --frozen-lockfile && pnpm build && pnpm check:assets

licenses: ## Fail on a dependency license that is not allowlisted (backend, CLI, frontend)
	sh scripts/license_reports.sh check

notices: ## Regenerate THIRD_PARTY_NOTICES.md from the lockfiles
	sh scripts/license_reports.sh notices

test-scripts: ## Unit tests for scripts/: licenses.py, and install.sh against stubs (sh and dash)
	python3 -m unittest discover -s scripts -p 'test_*.py'

audit: ## Known-vulnerability scan of locked production dependencies (needs network; in `ci`)
	@# pip-audit (via uvx) checks the exact versions in uv.lock against the PyPI/OSV advisories;
	@# pnpm audit checks pnpm-lock.yaml's production dependencies. Both query the network, as do
	@# `build` and `image-scan`, so `make ci` already needs it; run this target alone to re-check.
	@mkdir -p $(DEV_DATA)/audit
	@cd backend && uv export -q --frozen --no-dev --no-hashes --no-emit-project -o $(DEV_DATA)/audit/backend.txt
	@cd clients/slipcasectl && uv export -q --frozen --no-dev --no-hashes --no-emit-project -o $(DEV_DATA)/audit/cli.txt
	@echo "pip-audit: backend (uv.lock, production dependencies)"
	uvx pip-audit==2.10.1 --strict --progress-spinner off --no-deps --disable-pip -r $(DEV_DATA)/audit/backend.txt
	@echo "pip-audit: slipcasectl (uv.lock, production dependencies)"
	uvx pip-audit==2.10.1 --strict --progress-spinner off --no-deps --disable-pip -r $(DEV_DATA)/audit/cli.txt
	@echo "pnpm audit: frontend (pnpm-lock.yaml, production; fails on high or critical)"
	cd frontend && pnpm audit --prod --audit-level high

smoke: ## Install smoke test: build image, empty volume, arbitrary UID, setup, /readyz
	sh scripts/install_smoke.sh

install-e2e: ## Installer end to end on Docker: bundle install, claim, rerun, backup, restore, doctor
	E2E_IMAGE=$(IMAGE) sh scripts/install_e2e.sh

image-scan: ## Trivy scan of the built image (IMAGE=slipcase:dev); fails on fixable CRITICAL/HIGH
	docker run --rm -v /var/run/docker.sock:/var/run/docker.sock aquasec/trivy:0.70.0@sha256:be1190afcb28352bfddc4ddeb71470835d16462af68d310f9f4bca710961a41e image \
	  --scanners vuln --severity CRITICAL,HIGH --ignore-unfixed --exit-code 1 $(IMAGE)

notices-check: ## Fail if THIRD_PARTY_NOTICES.md is stale
	sh scripts/license_reports.sh notices --verify

gate: ## Scripted milestone gate demo against the built image (IMAGE=slipcase:dev)
	GATE_IMAGE=$(IMAGE) bash scripts/m1_gate_demo.sh

build-multiarch: ## Multi-arch image build (amd64 + arm64, no push; amd64 is emulated and slow)
	docker buildx build --platform linux/amd64,linux/arm64 -t $(IMAGE)-multiarch .

PERF_DIR   ?= $(CURDIR)/.perf
PERF_IMAGE ?=

perf: ## M8-06 load test: seed 10k Works / 20k Holdings, start a real server, bench, write docs/performance.md (PERF_IMAGE=slipcase:dev adds container memory)
	rm -rf $(PERF_DIR) && mkdir -p $(PERF_DIR)/data $(PERF_DIR)/backups $(PERF_DIR)/work
	cd backend && uv sync --locked --quiet
	cd backend && DATA_DIR=$(PERF_DIR)/data BACKUP_DIR=$(PERF_DIR)/backups uv run python ../scripts/perf/seed.py
	cd backend && DATA_DIR=$(PERF_DIR)/data BACKUP_DIR=$(PERF_DIR)/backups uv run python ../scripts/perf/bench.py \
	  --workdir $(PERF_DIR)/work --json $(PERF_DIR)/result.json --doc ../docs/performance.md \
	  $(if $(PERF_IMAGE),--image $(PERF_IMAGE))

ci: ## Run the GitHub CI checks and container verification locally
	$(MAKE) lint test test-e2e api-schema-check licenses notices-check audit build-host-cli build
	SMOKE_IMAGE=$(IMAGE) sh scripts/install_smoke.sh
	E2E_IMAGE=$(IMAGE) sh scripts/install_e2e.sh
	$(MAKE) image-scan gate

ci-full: ci build-multiarch ## `ci` plus the multi-arch build

website-dev: ## Start the website dev server
	cd website && pnpm dev

website-build: ## Build the GitHub Pages website
	cd website && pnpm build

website-test: ## Run website unit tests
	cd website && pnpm test

website-check: ## Verify the website build, assets, and internal links
	cd website && pnpm check
