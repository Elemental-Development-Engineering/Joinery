#!/bin/sh
set -eu
umask 077
out=${1:?new absolute output directory outside checkout}
case "$out" in /*) ;; *) exit 2;; esac
test -z "$(git status --porcelain)"
mkdir "$out"
git rev-parse HEAD >"$out/commit"
uv sync --locked
uv build --wheel -o "$out"
uv export --locked --no-dev --extra web --extra images --format cyclonedx1.5 > "$out/python.cdx.json"
uv run python scripts/licenses.py > "$out/licenses.json"
(
  cd packages/ui
  npm ci --ignore-scripts
  npm test
  npm pack --ignore-scripts --pack-destination "$out"
  npm sbom --sbom-format cyclonedx > "$out/ui.cdx.json"
)
cp requirements.lock requirements-web.lock scripts/install-reference.sh LICENSE "$out/"
(cd "$out" && sha256sum ./* > SHA256SUMS && sha256sum -c SHA256SUMS)
