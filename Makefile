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
	LOCK="$(CURDIR)/requirements.lock"; \
	TMPDIR_CHECK="$$(mktemp -d)"; \
	trap 'rm -rf "$$TMPDIR_CHECK"' EXIT; \
	python3 -m venv "$$TMPDIR_CHECK/venv"; \
	"$$TMPDIR_CHECK/venv/bin/pip" install --quiet --no-deps -r "$$LOCK"; \
	"$$TMPDIR_CHECK/venv/bin/pip" install --quiet --no-deps "$$WHEEL"; \
	cd "$$TMPDIR_CHECK" && "$$TMPDIR_CHECK/venv/bin/python" -c "import importlib.metadata as m, pathlib, joinery; from joinery.errors import AppError; from joinery.lock import InstanceLock; from joinery.db.engine import create_db_engine; from joinery.db.migrations import upgrade_database, restore_snapshot; p = pathlib.Path(joinery.__file__).resolve(); assert \"site-packages\" in p.parts, f\"unexpected import origin: {p}\"; reqs = [l.strip().split(\";\",1)[0].strip() for l in pathlib.Path(\"$$LOCK\").read_text().splitlines() if \"==\" in l and not l.lstrip().startswith(\"#\")]; mismatches = []; [mismatches.append((n, v, m.version(n))) for r in reqs for n, v in [r.split(\"==\",1)] if m.version(n) != v]; assert not mismatches, f\"locked version mismatch: {mismatches}\"; print(\"wheel-ok:\", joinery.__version__, p, \"locked_deps=\", len(reqs))"

container-smoke: build
	@sh scripts/container_smoke.sh
