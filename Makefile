.PHONY: lint typecheck test build wheel-check

lint:
	uv run ruff check packages examples tests
	uv run ruff format --check packages examples tests

typecheck:
	uv run mypy

test:
	uv run pytest

build:
	rm -rf dist
	uv build --wheel

wheel-check: build
	rm -rf /tmp/joinery-wheel-venv
	python3 -m venv /tmp/joinery-wheel-venv
	/tmp/joinery-wheel-venv/bin/pip install --quiet --no-deps dist/elemental_joinery-*.whl
	/tmp/joinery-wheel-venv/bin/python -c "import joinery; from joinery.errors import AppError; from joinery.lock import InstanceLock; from joinery.db.engine import create_db_engine; print(\"wheel-ok:\", joinery.__version__)"
	rm -rf /tmp/joinery-wheel-venv
