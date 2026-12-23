.PHONY: start service-install service-uninstall

start:
	uv run medier

service-install:
	uv sync --locked
	.venv/bin/python scripts/service.py install

service-uninstall:
	.venv/bin/python scripts/service.py uninstall
