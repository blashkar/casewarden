AGENT := services/agent
UV := uv --directory $(AGENT)

.PHONY: help hooks up db e2e e2e-update down reset corpus corpus-eval eval-db injection seed audit check lint format test test-rls private web keys

help:
	@echo "make up       build and start the whole stack (needs .env, see .env.example); web on :3000"
	@echo "make db       start only Postgres and migrate, for running tests"
	@echo "make reset    recreate the database, migrate and seed"
	@echo "make eval-db  generate the evaluation world and seed the casewarden_eval database with it"
	@echo "make check    lint and all tests"
	@echo "make hooks    enable the pre-commit secret and private-data checks"

hooks:
	git config core.hooksPath .githooks

# The whole stack: Postgres, setup (migrate, world, seed an empty database), API :8100, MCP :8200, dispatcher,
# web :3000, all on loopback. Starting it again keeps the stored data; `make reset` replaces it.
# The agent-token key pair in .env, made on first run (docs/adr/0013); an existing key is never replaced.
keys:
	scripts/ensure-agent-keys.sh

up: keys
	docker compose up -d --build --wait

db:
	docker compose up -d --wait db
	$(UV) run casewarden-migrate

down:
	docker compose down

# Recreates the casewarden database only; other databases in the same server (an eval run's) are left alone.
reset:
	docker compose up -d --wait db
	docker compose exec -T db dropdb -U postgres --if-exists --force casewarden
	docker compose exec -T db createdb -U postgres casewarden
	$(UV) run casewarden-migrate
	$(MAKE) corpus seed

corpus:
	python3 corpus/generate.py

seed:
	$(UV) run casewarden-seed

# The evaluation world: the core world plus families of near-duplicate documents, many versions, decoys and a
# hundred cases (corpus/generate_eval.py). It lives in its own database, so the app and the tests keep the core.
# EVAL_EMBEDDER must match the --embedder of the eval run.
EVAL_DB := casewarden_eval
EVAL_EMBEDDER ?= ollama:nomic-embed-text

corpus-eval:
	python3 corpus/generate_eval.py

eval-db: corpus-eval
	docker compose up -d --wait db
	docker compose exec -T db dropdb -U postgres --if-exists --force $(EVAL_DB)
	docker compose exec -T db createdb -U postgres $(EVAL_DB)
	CW_DB_NAME=$(EVAL_DB) $(UV) run casewarden-migrate
	CW_DB_NAME=$(EVAL_DB) $(UV) run casewarden-seed --world $(CURDIR)/corpus/out/world-eval.json --embedder $(EVAL_EMBEDDER)

# The injected-letter study, on its own copy of the evaluation world: it plants and removes text, and runs letters.
# INJECTION_MODEL is fake (the default) or ollama.
INJECTION_DB := casewarden_injection
INJECTION_MODEL ?= fake
injection: corpus-eval
	docker compose up -d --wait db
	docker compose exec -T db dropdb -U postgres --if-exists --force $(INJECTION_DB)
	docker compose exec -T db createdb -U postgres $(INJECTION_DB)
	CW_DB_NAME=$(INJECTION_DB) $(UV) run casewarden-migrate
	CW_DB_NAME=$(INJECTION_DB) $(UV) run casewarden-seed --world $(CURDIR)/corpus/out/world-eval.json --embedder $(EVAL_EMBEDDER)
	CW_DB_NAME=$(INJECTION_DB) $(UV) run casewarden-injection --model $(INJECTION_MODEL) --embedder $(EVAL_EMBEDDER)

lint:
	$(UV) run ruff check src tests
	$(UV) run ruff format --check src tests
	$(UV) run mypy src

format:
	$(UV) run ruff format src tests

test:
	$(UV) run pytest -q

test-rls:
	$(UV) run pytest -q tests/test_rls.py tests/test_approvals.py

private:
	scripts/check-private-test.sh
	scripts/check-private.sh
	scripts/check-review-ids-test.sh
	scripts/check-review-ids.sh

web:
	cd apps/web && pnpm install --frozen-lockfile && pnpm typecheck && pnpm test && pnpm build

# The UX regression suite, inside the pinned Playwright image on the stack's network (make up first). It reseeds
# the stack and starts the agent-down web service used by the outage test. E2E_ARGS passes extra options.
# Its version is the one of @playwright/test in apps/web/package.json: bump both together (a guard test checks it).
PLAYWRIGHT_IMAGE := mcr.microsoft.com/playwright:v1.66.0-noble@sha256:34fd38488e4367bb217f88795119f8f07eb2822ee8684d7f24d3430945319bbe
E2E_OTLP := http://otlp-sink:4318
E2E_ENV = -e CI -e POSTGRES_PASSWORD -e CW_WEB_SESSION_SECRET -e CW_WEB_URL=http://web-app:3000 -e CW_OTLP_SINK=$(E2E_OTLP) \
	-e CW_WEB_DOWN_URL=http://web-agent-down:3000 -e CW_E2E_DB_HOST=db -e CW_E2E_DB_PORT=5432

# The browser suite acts quickly as a few users, so its stack runs with a rate limit it cannot reach.
e2e: keys
	CW_RATE_LIMIT=$${E2E_RATE_LIMIT:-10000} CW_OTLP_ENDPOINT=$(E2E_OTLP) docker compose --profile e2e up -d --wait
	docker compose run --rm setup casewarden-seed > /dev/null
	set -a; [ -f .env ] && . ./.env; set +a; \
	docker run --rm --network casewarden_default --ipc=host $(E2E_ENV) -v "$$PWD/apps/web":/work -w /work \
		$(PLAYWRIGHT_IMAGE) npx playwright test $(E2E_ARGS)

e2e-update:
	$(MAKE) e2e E2E_ARGS="--update-snapshots"

# Locked dependencies against advisory databases; fails on a fixable advisory (scripts/audit_dependencies.py).
audit:
	$(UV) run --group audit python ../../scripts/audit_dependencies.py

check: lint test private web
