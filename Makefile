.PHONY: lint typecheck test build wheel-check container-smoke

lint:
	uv run ruff check packages examples tests
	uv run ruff format --check packages examples tests

typecheck:
	uv run mypy

test:
	uv run pytest -v

build:
	rm -rf dist
	uv build --wheel

wheel-check: build
	@set -eu; \
	WHEEL="$$(ls "$(CURDIR)"/dist/elemental_joinery-*.whl | head -n1)"; \
	TMPDIR_CHECK="$$(mktemp -d)"; \
	trap 'rm -rf "$$TMPDIR_CHECK"' EXIT; \
	python3 -m venv "$$TMPDIR_CHECK/venv"; \
	"$$TMPDIR_CHECK/venv/bin/pip" install --quiet "$$WHEEL"; \
	cd "$$TMPDIR_CHECK" && "$$TMPDIR_CHECK/venv/bin/python" -c "import pathlib, joinery; from joinery.errors import AppError; from joinery.lock import InstanceLock; from joinery.db.engine import create_db_engine; from joinery.db.migrations import upgrade_database; p = pathlib.Path(joinery.__file__).resolve(); assert \"site-packages\" in p.parts, f\"unexpected import origin: {p}\"; print(\"wheel-ok:\", joinery.__version__, p)"

container-smoke: build
	@sh scripts/container_smoke.sh
