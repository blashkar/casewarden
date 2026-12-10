.PHONY: help hooks check private

help:
	@echo "make check    lint and all tests"
	@echo "make hooks    enable the pre-commit secret and private-data checks"

hooks:
	git config core.hooksPath .githooks

private:
	scripts/check-private-test.sh
	scripts/check-private.sh
	scripts/check-review-ids-test.sh
	scripts/check-review-ids.sh

check: private
