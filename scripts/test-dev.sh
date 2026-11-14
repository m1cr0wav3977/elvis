#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
COMPOSE_FILE="${ROOT_DIR}/docker-compose-dev.yml"

"${ROOT_DIR}/scripts/build.sh"
docker compose -f "$COMPOSE_FILE" up --build --detach

export ELVIS_MANAGER1_URL="${ELVIS_MANAGER1_URL:-http://127.0.0.1:8081}"
export ELVIS_MANAGER2_URL="${ELVIS_MANAGER2_URL:-http://127.0.0.1:8082}"
export ELVIS_MANAGER3_URL="${ELVIS_MANAGER3_URL:-http://127.0.0.1:8083}"
export ELVIS_WORKER1_URL="${ELVIS_WORKER1_URL:-http://127.0.0.1:8084}"
export ELVIS_WORKER2_URL="${ELVIS_WORKER2_URL:-http://127.0.0.1:8085}"
export ELVIS_WORKER3_URL="${ELVIS_WORKER3_URL:-http://127.0.0.1:8086}"

python3 "${ROOT_DIR}/scripts/test_demo.py"
printf '\nRecent node logs:\n'
docker compose -f "$COMPOSE_FILE" logs --tail=30
printf '\nFollow live node logs with:\n  docker compose -f %s logs --follow\n' "$COMPOSE_FILE"