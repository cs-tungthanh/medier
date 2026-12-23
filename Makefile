.PHONY: start service-install service-uninstall

start:
	uv run medier

service-install:
	uv sync --locked
	.venv/bin/python scripts/service.py install

service-uninstall:
	.venv/bin/python scripts/service.py uninstall

.PHONY: test update-extractors

test:
	uv run --locked pytest -q

# Test the upgraded lock in a throwaway environment so the checkout's .venv,
# which a running bot uses, stays unchanged. Put the old lock back on failure.
update-extractors:
	@env=$$(mktemp -d) && trap 'rm -rf "$$env"' EXIT && cp uv.lock "$$env/uv.lock" && \
	uv lock --upgrade-package yt-dlp --upgrade-package gallery-dl && \
	if ! UV_PROJECT_ENVIRONMENT="$$env/venv" uv run --locked pytest -q; then \
		cp "$$env/uv.lock" uv.lock; \
		echo "Update failed its tests; uv.lock restored." >&2; exit 1; \
	fi

.PHONY: check-link e2e-login e2e

check-link:
	uv run --locked python scripts/check_link.py

e2e-login:
	uv run --locked --group e2e python scripts/e2e.py --login

e2e:
	uv run --locked --group e2e python scripts/e2e.py
