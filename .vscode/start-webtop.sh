#!/usr/bin/env bash
set -euo pipefail

project=${WORK_JATT_COMPOSE_PROJECT:?Rebuild and open the Work-JATT devcontainer first}
devcontainer=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.devcontainer" && pwd)
profile=$devcontainer/webtop
socket=/var/run/docker.sock

if [[ ! -S $socket ]]; then
    printf 'The Docker host socket is unavailable at %s.\n' "$socket" >&2
    exit 1
fi

if ! sudo -n docker compose version >/dev/null 2>&1; then
    sudo -n apk add --no-cache docker-cli docker-compose
fi

exec sudo -n docker --host "unix://$socket" compose \
    --project-name "$project" \
    --env-file "$profile/.env" \
    -f "$profile/compose.yaml" \
    -f "$profile/compose.extensions.yaml" \
    -f "$devcontainer/compose.yaml" \
    up --detach --build --no-deps webtop
