AGENT := services/agent
UV := uv --directory $(AGENT)

.PHONY: help hooks check private up db down reset corpus seed lint format test test-rls web

help:
	@echo "make up       build and start the whole stack (needs .env, see .env.example); web on :3000"
	@echo "make db       start only Postgres and migrate, for running tests"
	@echo "make reset    recreate the database, migrate and seed"
	@echo "make check    lint and all tests"
	@echo "make hooks    enable the pre-commit secret and private-data checks"

hooks:
	git config core.hooksPath .githooks

# The whole stack: Postgres, setup (migrate, world, seed), API :8100, MCP :8200, web :3000, all on loopback.
up:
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

check: lint test private web
