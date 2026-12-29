#!/bin/sh
# Requires a configured multi-platform builder. Exports OCI only.
set -eu
out=${1:?new OCI tar path required}
test ! -e "$out"
make build
docker buildx build --platform linux/amd64,linux/arm64 -f examples/reference-app/Dockerfile \
  --output "type=oci,dest=$out" .
