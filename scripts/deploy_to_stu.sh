#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REMOTE_HOST="${ELVIS_STU_SSH_TARGET:-dicesajm@stu.cs.jmu.edu}"
if [[ "${1:-}" == "--force" && $# -eq 1 ]]; then
    : # Kept for compatibility; stopped deployments can be replaced without it.
elif [[ $# -ne 0 ]]; then
    printf 'Usage: %s [--force]\n' "$0" >&2
    exit 2
fi

python3 "$ROOT_DIR/scripts/configure_lab.py" --ensure

ssh "$REMOTE_HOST" 'bash -s' <<'REMOTE'
set -euo pipefail
python3 - <<'PY'
import socket

busy = []
for port in range(8081, 8087):
    with socket.socket() as sock:
        try:
            sock.bind(("0.0.0.0", port))
        except OSError:
            busy.append(port)
if busy:
    raise SystemExit("Ports already in use: " + ", ".join(map(str, busy)) +
                     ". Run stop-stu.sh before deploying.")
PY
REMOTE

"${ROOT_DIR}/scripts/build.sh"

# Stream credentials over SSH to a private directory, never through ~/www.
python3 "$ROOT_DIR/scripts/stu_config.py" | ssh "$REMOTE_HOST" "python3 -c '
import json, os, secrets, socket, stat, sys
from pathlib import Path
configs = json.load(sys.stdin)
names = [f\"{role}{n}.ini\" for role in (\"manager\", \"worker\") for n in range(1, 4)] + [\"operator.ini\"]
if set(configs) != set(names) or not all(isinstance(configs[name], str) for name in names):
    raise SystemExit(\"Invalid configuration bundle\")
directory = Path.home() / \".elvis-lab\"
directory.mkdir(mode=0o700, exist_ok=True)
dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
temporary = []
try:
    os.fchmod(dir_fd, 0o700)
    busy = []
    for port in range(8081, 8087):
        with socket.socket() as sock:
            try:
                sock.bind((\"0.0.0.0\", port))
            except OSError:
                busy.append(port)
    if busy:
        raise SystemExit(\"Ports already in use: \" + \", \".join(map(str, busy)) +
                         \". Run stop-stu.sh before deploying.\")
    web = Path.home() / \"www\"
    legacy_names = [f\"{role}{n}\" for role in (\"manager\", \"worker\") for n in range(1, 4)]
    legacy_files = [web / f\"{name}.{suffix}\" for name in legacy_names
                    for suffix in (\"pid\", \"log\", \"ini\")] + [
                        web / \"operator.ini\", web / \"init-stu.sh\"]
    for name in legacy_names:
        pid_path = web / (name + \".pid\")
        if pid_path.is_symlink():
            raise SystemExit(\"Unverified PID file: \" + str(pid_path) + \"; run stop-stu.sh\")
        try:
            pid = int(pid_path.read_text().strip())
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            raise SystemExit(\"Unverified PID file: \" + str(pid_path) + \"; run stop-stu.sh\")
        if pid <= 1:
            raise SystemExit(\"Unverified PID file: \" + str(pid_path) + \"; run stop-stu.sh\")
        try:
            state = Path(f\"/proc/{pid}/stat\").read_text().rsplit(\")\", 1)[1].split()[0]
        except FileNotFoundError:
            continue
        except (OSError, IndexError):
            raise SystemExit(\"Cannot verify PID: \" + str(pid) + \"; run stop-stu.sh\")
        if state != \"Z\":
            raise SystemExit(\"PID still running: \" + str(pid) + \"; run stop-stu.sh\")
    for path in legacy_files:
        if path.is_symlink():
            raise SystemExit(\"Refusing symlink: \" + str(path))
        if path.is_dir() and not path.is_symlink():
            raise SystemExit(\"Refusing to remove directory: \" + str(path))
    for name in (\"elvis-node\", \"init-stu.sh\", \"test-stu.sh\", \"stop-stu.sh\",
                 \"stu_nodes.py\", \"test_demo.py\"):
        path = web / name
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise SystemExit(\"Refusing non-regular deployment file: \" + str(path))
    for name in names:
        try:
            mode = os.stat(name, dir_fd=dir_fd, follow_symlinks=False).st_mode
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(mode):
            raise SystemExit(\"Refusing non-regular credential: \" + name)
    for name in names:
        temp = \".\" + name + \".\" + secrets.token_hex(16)
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=dir_fd)
        temporary.append(temp)
        with os.fdopen(fd, \"w\") as output:
            os.fchmod(output.fileno(), 0o600)
            output.write(configs[name])
    for path in legacy_files:
        path.unlink(missing_ok=True)
    for name, temp in zip(names, temporary):
        try:
            mode = os.stat(name, dir_fd=dir_fd, follow_symlinks=False).st_mode
        except FileNotFoundError:
            pass
        else:
            if not stat.S_ISREG(mode):
                raise SystemExit(\"Refusing non-regular credential: \" + name)
        os.replace(temp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
finally:
    for temp in temporary:
        try:
            os.unlink(temp, dir_fd=dir_fd)
        except FileNotFoundError:
            pass
    os.close(dir_fd)
'"

scp \
    "$ROOT_DIR/build/elvis-node" \
    "$ROOT_DIR/scripts/test-stu.sh" \
    "$ROOT_DIR/scripts/stop-stu.sh" \
    "$ROOT_DIR/scripts/stu_nodes.py" \
    "$ROOT_DIR/scripts/test_demo.py" \
    "${REMOTE_HOST}:~/www/"

ssh "$REMOTE_HOST" 'bash -s' <<'REMOTE'
set -euo pipefail
cd "$HOME/www"
chmod +x elvis-node test-stu.sh stop-stu.sh
if ! python3 stu_nodes.py start; then
    printf 'Startup failed. Inspect the logs, run stop-stu.sh, and redeploy.\n' >&2
    exit 1
fi
if ! python3 test_demo.py ready --stu; then
    printf 'Nodes did not become ready. Inspect the logs, run stop-stu.sh, and redeploy.\n' >&2
    exit 1
fi
printf 'Deployed and started nodes in %s. On Stu, run ./test-stu.sh.\n' "$PWD"
REMOTE
