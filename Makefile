PYTHON ?= python3
.PHONY: web check
web:
	npm --prefix web ci --ignore-scripts
	npm --prefix web run build

check: web
	$(PYTHON) -m ruff check
	$(PYTHON) -m ruff format --check
	$(PYTHON) -m tla_ci --config config/example.yaml check
	$(PYTHON) -m pytest -q
