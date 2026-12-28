#!/bin/sh
set -eu

IMAGE="${SMOKE_IMAGE:-joinery-ref:smoke}"
PORT="${SMOKE_PORT:-18200}"
VOL="joinery-ref-smoke-$$"
C1="joinery-ref-smoke-c1-$$"
C2="joinery-ref-smoke-c2-$$"
TOKEN="smoke-token-$$"
C2_LOG="$(mktemp)"

cleanup() {
  docker rm -f "$C1" "$C2" >/dev/null 2>&1 || true
  docker volume rm "$VOL" >/dev/null 2>&1 || true
  rm -f "$C2_LOG"
}
trap cleanup EXIT

docker build -f examples/reference-app/Dockerfile -t "$IMAGE" .
docker volume create "$VOL" >/dev/null

# Start primary instance (loopback-only host bind)
docker run -d --name "$C1" \
  -p "127.0.0.1:${PORT}:8080" \
  -v "${VOL}:/data" \
  -e "JOINERY_REF_TOKEN=${TOKEN}" \
  "$IMAGE" >/dev/null

for i in $(seq 1 30); do
  if curl -sf "http://127.0.0.1:${PORT}/readyz" >/dev/null 2>&1; then
    break
  fi
  sleep 0.5
done
curl -sf "http://127.0.0.1:${PORT}/readyz" | grep -q "\"status\":\"ready\""

# Create a synthetic collection via authenticated API
CID="$(curl -sf -X POST "http://127.0.0.1:${PORT}/api/v1/collections" \
  -H "Authorization: Bearer ${TOKEN}" \
  -H "Content-Type: application/json" \
  -d "{\"title\":\"Smoke Collection\"}" | python3 -c "import sys,json; print(json.load(sys.stdin)[\"id\"])")"

# Second container against same volume MUST fail InstanceLock (bounded timeout)
if timeout 30 docker run --rm --name "$C2" -v "${VOL}:/data" -e "JOINERY_REF_TOKEN=${TOKEN}" "$IMAGE" >"$C2_LOG" 2>&1; then
  echo "ERROR: second container unexpectedly started on locked data volume"
  exit 1
fi
grep -qi "InstanceInUse\|already locked" "$C2_LOG"

# Restart primary container and verify persistence
docker restart "$C1" >/dev/null
for i in $(seq 1 30); do
  if curl -sf "http://127.0.0.1:${PORT}/readyz" >/dev/null 2>&1; then
    break
  fi
  sleep 0.5
done
curl -sf -H "Authorization: Bearer ${TOKEN}" "http://127.0.0.1:${PORT}/api/v1/collections" | grep -q "$CID"

echo "CONTAINER_SMOKE_OK image=${IMAGE} port=${PORT} collection=${CID}"
