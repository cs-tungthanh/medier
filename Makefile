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

update-extractors:
	uv lock --upgrade-package yt-dlp --upgrade-package gallery-dl
	$(MAKE) test
