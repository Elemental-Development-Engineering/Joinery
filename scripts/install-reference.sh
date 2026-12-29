#!/bin/sh
# Local operator template. Uses only an existing content-pinned image and fresh volume.
set -eu
image=${1:?supply the exact local sha256 image ID}
volume=${2:?supply a new named volume}
printf '%s\n' "$image" | grep -Eq '^sha256:[0-9a-f]{64}$'
printf '%s\n' "$volume" | grep -Eq '^joinery-[a-z0-9-]+$'
test "$(docker image inspect --format '{{.Id}}' "$image")" = "$image"
test "$(docker image inspect --format '{{.Config.User}}' "$image")" = '10001:10001'
if docker volume inspect "$volume" >/dev/null 2>&1; then
  echo 'Existing data requires a separate upgrade or rollback drill' >&2
  exit 1
fi
docker volume create "$volume" >/dev/null
docker run --pull=never -d --name "$volume" --cap-drop=ALL --security-opt=no-new-privileges \
  --mount "source=$volume,target=/data" -p 127.0.0.1:18200:8080 \
  -e JOINERY_ALLOW_INSECURE_HTTP=true "$image" >/dev/null
printf '{"container":"%s","setup_path":"/data/locks/setup-code.txt"}\n' "$volume"
