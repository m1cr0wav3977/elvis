#!/usr/bin/env bash
# One-touch entry point: build the node binary, then bring up the demo network.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

python3 "${ROOT_DIR}/scripts/configure_lab.py" --ensure
"${ROOT_DIR}/scripts/build.sh"
COMPOSE_FILE="${ROOT_DIR}/docker-compose-dev.yml"
docker compose -f "$COMPOSE_FILE" up --build --no-start --force-recreate
for role in manager worker; do
    for number in 1 2 3; do
        name="${role}${number}"
        docker compose -f "$COMPOSE_FILE" cp \
            "${ROOT_DIR}/.elvis-lab/${name}.ini" "${name}:/app/configs/${name}.ini"
    done
done
docker compose -f "$COMPOSE_FILE" start
ELVIS_MANAGER1_URL=http://127.0.0.1:8081 \
ELVIS_MANAGER2_URL=http://127.0.0.1:8082 \
ELVIS_MANAGER3_URL=http://127.0.0.1:8083 \
ELVIS_WORKER1_URL=http://127.0.0.1:8084 \
ELVIS_WORKER2_URL=http://127.0.0.1:8085 \
ELVIS_WORKER3_URL=http://127.0.0.1:8086 \
    python3 "${ROOT_DIR}/scripts/test_demo.py" ready
printf 'Nodes started. Run ./scripts/test-dev.sh to exercise the network.\n'
