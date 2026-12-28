#!/bin/sh
set -eu

IMAGE="${SMOKE_IMAGE:-joinery-ref:smoke}"
PORT="${SMOKE_PORT:-18200}"
VOL="joinery-ref-smoke-$$"
C1="joinery-ref-smoke-c1-$$"
C2="joinery-ref-smoke-c2-$$"
C2_LOG="$(mktemp)"
COOKIE_JAR="$(mktemp)"

cleanup() {
  docker rm -f "$C1" "$C2" >/dev/null 2>&1 || true
  docker volume rm "$VOL" >/dev/null 2>&1 || true
  rm -f "$C2_LOG" "$COOKIE_JAR"
}
trap cleanup EXIT

docker build -f examples/reference-app/Dockerfile -t "$IMAGE" .
docker volume create "$VOL" >/dev/null

# Start primary instance (loopback-only host bind)
docker run -d --name "$C1" \
  -p "127.0.0.1:${PORT}:8080" \
  -v "${VOL}:/data" \
  -e "JOINERY_ALLOW_INSECURE_HTTP=true" \
  "$IMAGE" >/dev/null

for i in $(seq 1 30); do
  if curl -sf "http://127.0.0.1:${PORT}/readyz" >/dev/null 2>&1; then
    break
  fi
  sleep 0.5
done
curl -sf "http://127.0.0.1:${PORT}/readyz" | grep -q "\"status\":\"ready\""
curl -sf "http://127.0.0.1:${PORT}/api/v1/setup" | grep -q "\"setup_required\":true"

# Read one-time setup code from private handoff file inside container and claim owner
CODE="$(docker exec "$C1" cat /data/locks/setup-code.txt | tr -d "\r\n")"
ORIGIN="http://127.0.0.1:${PORT}"
CSRF="$(curl -sf -c "$COOKIE_JAR" -X POST "${ORIGIN}/api/v1/setup" \
  -H "Origin: ${ORIGIN}" \
  -H "Content-Type: application/json" \
  -d "{\"setup_code\":\"${CODE}\",\"username\":\"smokeadmin\",\"display_name\":\"Smoke Owner\",\"password\":\"a-very-strong-smoke-pass\"}" \
  | python3 -c "import sys,json; print(json.load(sys.stdin)[\"csrf_token\"])")"

# Create synthetic collection via cookie + CSRF
CID="$(curl -sf -b "$COOKIE_JAR" -X POST "${ORIGIN}/api/v1/collections" \
  -H "Origin: ${ORIGIN}" \
  -H "X-CSRF-Token: ${CSRF}" \
  -H "Content-Type: application/json" \
  -d "{\"title\":\"Smoke Collection\"}" | python3 -c "import sys,json; print(json.load(sys.stdin)[\"id\"])")"

# Second container against same volume MUST fail InstanceLock (bounded timeout)
if timeout 30 docker run --rm --name "$C2" -v "${VOL}:/data" "$IMAGE" >"$C2_LOG" 2>&1; then
  echo "ERROR: second container unexpectedly started on locked data volume"
  exit 1
fi
grep -qi "InstanceInUse\|already locked" "$C2_LOG"

# Restart primary container and verify session + collection persistence
docker restart "$C1" >/dev/null
for i in $(seq 1 30); do
  if curl -sf "${ORIGIN}/readyz" >/dev/null 2>&1; then
    break
  fi
  sleep 0.5
done
curl -sf -b "$COOKIE_JAR" "${ORIGIN}/api/v1/collections" | grep -q "$CID"

echo "CONTAINER_SMOKE_OK image=${IMAGE} port=${PORT} collection=${CID}"
