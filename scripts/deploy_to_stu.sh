#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REMOTE_HOST="${ELVIS_STU_SSH_TARGET:-dicesajm@stu.cs.jmu.edu}"
LOCAL_TMP="$(mktemp -d)"

cleanup() {
    rm -f \
        "$LOCAL_TMP/manager1.ini" \
        "$LOCAL_TMP/manager2.ini" \
        "$LOCAL_TMP/manager3.ini" \
        "$LOCAL_TMP/worker1.ini" \
        "$LOCAL_TMP/worker2.ini" \
        "$LOCAL_TMP/worker3.ini"
    rmdir "$LOCAL_TMP"
}
trap cleanup EXIT

"${ROOT_DIR}/scripts/build.sh"

python3 - "$ROOT_DIR/configs/manager1.ini" "$LOCAL_TMP" <<'PY'
import configparser
import sys
from pathlib import Path

source_config = configparser.ConfigParser()
if not source_config.read(sys.argv[1]):
    raise SystemExit(f"Could not read manager config: {sys.argv[1]}")
token = source_config.get("auth", "order_token", fallback="").strip()
if not token:
    raise SystemExit("configs/manager1.ini must define [auth] order_token")

output_dir = Path(sys.argv[2])
nodes = (
    ("manager1", "manager", 1, 4),
    ("manager2", "manager", 2, 5),
    ("manager3", "manager", 3, 6),
    ("worker1", "worker", 4, 1),
    ("worker2", "worker", 5, 2),
    ("worker3", "worker", 6, 3),
)

for name, role, port, peer_port in nodes:
    config = configparser.ConfigParser()
    config["node"] = {
        "type": role,
        "id": name.replace("manager", "manager-").replace("worker", "worker-"),
        "ip": f"127.0.0.{10 + port}",
        "host": "0.0.0.0",
        "port": str(8080 + port),
        "peer_port": str(8080 + peer_port),
    }
    config["auth"] = {"order_token": token}
    with (output_dir / f"{name}.ini").open("w") as output:
        config.write(output)
PY

config_files=(
    "$LOCAL_TMP/manager1.ini"
    "$LOCAL_TMP/manager2.ini"
    "$LOCAL_TMP/manager3.ini"
    "$LOCAL_TMP/worker1.ini"
    "$LOCAL_TMP/worker2.ini"
    "$LOCAL_TMP/worker3.ini"
)

scp \
    "$ROOT_DIR/build/elvis-node" \
    "${config_files[@]}" \
    "$ROOT_DIR/scripts/test-stu.sh" \
    "$ROOT_DIR/scripts/test_demo.py" \
    "${REMOTE_HOST}:~/www/"

ssh "$REMOTE_HOST" 'bash -s' <<'REMOTE'
set -euo pipefail
REMOTE_DIR="$HOME/www"
cd "$REMOTE_DIR"

python3 - <<'PY'
import socket

busy = []
for port in range(8081, 8087):
    sock = socket.socket()
    try:
        sock.bind(("127.0.0.1", port))
    except OSError:
        busy.append(port)
    finally:
        sock.close()
if busy:
    raise SystemExit(
        "Ports already in use: "
        + ", ".join(map(str, busy))
        + ". Stop prior nodes manually before deploying."
    )
PY

chmod +x elvis-node test-stu.sh
chmod 600 manager1.ini manager2.ini manager3.ini worker1.ini worker2.ini worker3.ini

for name in manager1 manager2 manager3 worker1 worker2 worker3; do
    nohup "$REMOTE_DIR/elvis-node" --config "$REMOTE_DIR/$name.ini" \
        > "$REMOTE_DIR/$name.log" 2>&1 < /dev/null &
    echo "$!" > "$REMOTE_DIR/$name.pid"
done

printf 'Started six nodes. Logs: %s/{manager1,manager2,manager3,worker1,worker2,worker3}.log\n' "$REMOTE_DIR"
printf 'Test entry point: %s/test-stu.sh\n' "$REMOTE_DIR"
REMOTE
