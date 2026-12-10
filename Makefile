AGENT := services/agent
UV := uv --directory $(AGENT)

.PHONY: help hooks check private corpus seed lint format test test-rls

help:
	@echo "make check    lint and all tests"
	@echo "make hooks    enable the pre-commit secret and private-data checks"

hooks:
	git config core.hooksPath .githooks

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

check: lint test private
