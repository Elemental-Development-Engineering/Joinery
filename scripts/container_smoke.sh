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

set --
if [ -n "${JOINERY_BUILD_CA:-}" ]; then
  set -- --secret "id=build_ca,src=$JOINERY_BUILD_CA"
fi
docker build "$@" -f examples/reference-app/Dockerfile -t "$IMAGE" .
docker volume create "$VOL" >/dev/null

docker run -d --name "$C1" \
  -p "127.0.0.1:${PORT}:8080" \
  -v "${VOL}:/data" \
  -e "JOINERY_ALLOW_INSECURE_HTTP=true" \
  "$IMAGE" >/dev/null

ORIGIN="http://127.0.0.1:${PORT}"
for i in $(seq 1 30); do
  if curl -sf "${ORIGIN}/readyz" >/dev/null 2>&1; then break; fi
  sleep 0.5
done
curl -sf "${ORIGIN}/readyz" | grep -q '"status":"ready"'

CODE="$(docker exec "$C1" cat /data/locks/setup-code.txt | tr -d '\r\n')"
CSRF="$(curl -sf -c "$COOKIE_JAR" -X POST "${ORIGIN}/api/v1/setup" \
  -H "Origin: ${ORIGIN}" -H "Content-Type: application/json" \
  -d "{\"setup_code\":\"${CODE}\",\"username\":\"smokeadmin\",\"display_name\":\"Smoke Owner\",\"password\":\"a-very-strong-smoke-pass\"}" \
  | python3 -c 'import sys,json; print(json.load(sys.stdin)["csrf_token"])')"

# Idempotent collection create + replay verification
CID="$(curl -sf -b "$COOKIE_JAR" -X POST "${ORIGIN}/api/v1/collections" \
  -H "Origin: ${ORIGIN}" -H "X-CSRF-Token: ${CSRF}" -H "Idempotency-Key: smoke-col-1" \
  -H "Content-Type: application/json" \
  -d '{"title":"Smoke Collection"}' | python3 -c 'import sys,json; print(json.load(sys.stdin)["id"])')"
REPLAY_HDR="$(curl -sD - -o /dev/null -b "$COOKIE_JAR" -X POST "${ORIGIN}/api/v1/collections" \
  -H "Origin: ${ORIGIN}" -H "X-CSRF-Token: ${CSRF}" -H "Idempotency-Key: smoke-col-1" \
  -H "Content-Type: application/json" \
  -d '{"title":"Smoke Collection"}' | tr -d '\r' | grep -i '^x-idempotent-replay:' || true)"
echo "$REPLAY_HDR" | grep -qi 'true'

# Revision update (1 -> 2) and stale revision rejection (409)
curl -sf -b "$COOKIE_JAR" -X PATCH "${ORIGIN}/api/v1/collections/${CID}" \
  -H "Origin: ${ORIGIN}" -H "X-CSRF-Token: ${CSRF}" -H "Content-Type: application/json" \
  -d '{"title":"Smoke Renamed","expected_revision":1}' | grep -q '"revision":2'
STALE_CODE="$(curl -s -o /dev/null -w '%{http_code}' -b "$COOKIE_JAR" -X PATCH "${ORIGIN}/api/v1/collections/${CID}" \
  -H "Origin: ${ORIGIN}" -H "X-CSRF-Token: ${CSRF}" -H "Content-Type: application/json" \
  -d '{"title":"Stale","expected_revision":1}')"
test "$STALE_CODE" = "409"

# Scoped agent with items:read + items:write: ordinary PATCH requires human review (202)!
AID="$(curl -sf -b "$COOKIE_JAR" -X POST "${ORIGIN}/api/v1/agents" \
  -H "Origin: ${ORIGIN}" -H "X-CSRF-Token: ${CSRF}" -H "Content-Type: application/json" \
  -d "{\"name\":\"Smoke Agent\",\"scopes\":[\"items:read\",\"items:write\"],\"resource_grants\":[\"${CID}\"]}" \
  | python3 -c 'import sys,json; print(json.load(sys.stdin)["id"])')"
CRED_JSON="$(curl -sf -b "$COOKIE_JAR" -X POST "${ORIGIN}/api/v1/agents/${AID}/credentials" \
  -H "Origin: ${ORIGIN}" -H "X-CSRF-Token: ${CSRF}" -H "Content-Type: application/json" \
  -d '{}')"
CRED_ID="$(echo "$CRED_JSON" | python3 -c 'import sys,json; print(json.load(sys.stdin)["credential_id"])')"
AGENT_TOK="$(echo "$CRED_JSON" | python3 -c 'import sys,json; print(json.load(sys.stdin)["token"])')"

# Ordinary agent PATCH -> 202 PENDING proposal (canonical title NOT changed yet!)
PROP_RES="$(curl -s -w '\n%{http_code}' -X PATCH "${ORIGIN}/api/v1/collections/${CID}" \
  -H "Authorization: Bearer ${AGENT_TOK}" -H "Content-Type: application/json" \
  -d '{"title":"Agent Approved Title","expected_revision":2}')"
PROP_CODE="$(echo "$PROP_RES" | tail -n1)"
test "$PROP_CODE" = "202"
PID="$(echo "$PROP_RES" | head -n1 | python3 -c 'import sys,json; print(json.load(sys.stdin)["proposal_id"])')"
curl -sf -H "Authorization: Bearer ${AGENT_TOK}" "${ORIGIN}/api/v1/collections" | grep -q 'Smoke Renamed'

# Search shows pre-approval content while proposal is pending!
curl -sf -H "Authorization: Bearer ${AGENT_TOK}" "${ORIGIN}/api/v1/search?q=Renamed" | grep -q "Smoke Renamed"
# Owner approves proposal -> canonical title updated & revision -> 3!
curl -sf -b "$COOKIE_JAR" -X POST "${ORIGIN}/api/v1/proposals/${PID}/approve" \
  -H "Origin: ${ORIGIN}" -H "X-CSRF-Token: ${CSRF}" -H "Content-Type: application/json" \
  -d '{"rationale":"Smoke approved"}' | grep -q '"status":"APPROVED"'
curl -sf -H "Authorization: Bearer ${AGENT_TOK}" "${ORIGIN}/api/v1/collections" | grep -q 'Agent Approved Title'
curl -sf -H "Authorization: Bearer ${AGENT_TOK}" "${ORIGIN}/api/v1/search?q=Approved" | grep -q 'Agent Approved Title'
curl -sf -b "$COOKIE_JAR" "${ORIGIN}/api/v1/audit" | grep -q "$PID"

if timeout 30 docker run --rm --name "$C2" -v "${VOL}:/data" -e "JOINERY_ALLOW_INSECURE_HTTP=true" "$IMAGE" >"$C2_LOG" 2>&1; then
  echo "ERROR: second container unexpectedly started on locked data volume"
  exit 1
fi
grep -qi 'InstanceInUse\|already locked' "$C2_LOG"

test "$(curl -s -o /dev/null -w '%{http_code}' -X POST "$ORIGIN/mcp")" = 404
docker rm -f "$C1" >/dev/null
docker run -d --name "$C1" -p "127.0.0.1:${PORT}:8080" -v "${VOL}:/data" \
  -e JOINERY_ALLOW_INSECURE_HTTP=true -e JOINERY_ENABLE_MCP=true "$IMAGE" >/dev/null
for i in $(seq 1 30); do
  if curl -sf "${ORIGIN}/readyz" >/dev/null 2>&1; then break; fi
  sleep 0.5
done
curl -sf -b "$COOKIE_JAR" "${ORIGIN}/api/v1/collections" | grep -q 'Agent Approved Title'

sdk_call() {
  payload=$1
  shift
  printf '%s\n%s\n' "$AGENT_TOK" "$payload" | docker exec -i "$C1" sh -c '
    read -r JOINERY_TOKEN
    export JOINERY_TOKEN
    python -m joinery.cli http://127.0.0.1:8080/mcp "$@"
  ' sh "$@"
}
sdk_call '' | grep -q search.query
sdk_call '{"q":"Approved"}' search.query | grep -q 'Agent Approved Title'

curl -sf -b "$COOKIE_JAR" -X POST "${ORIGIN}/api/v1/agents/${AID}/credentials/${CRED_ID}/revoke" \
  -H "Origin: ${ORIGIN}" -H "X-CSRF-Token: ${CSRF}" >/dev/null
REV_CODE="$(curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer ${AGENT_TOK}" "${ORIGIN}/api/v1/collections")"
test "$REV_CODE" = "401"

echo "CONTAINER_SMOKE_OK image=${IMAGE} port=${PORT} collection=${CID} agent=${AID} proposal=${PID}"
