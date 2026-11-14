#!/usr/bin/env bash
set -euo pipefail

STU_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

printf 'Starting the six Stu nodes...\n'
if ! python3 "$STU_DIR/stu_nodes.py" start; then
    printf 'Startup failed. Inspect the error and run stop-stu.sh before retrying.\n' >&2
    exit 1
fi
printf '\nAssigning workers and linking managers...\n'
if ! python3 "$STU_DIR/test_demo.py" init --stu; then
    printf 'Initialization failed. Inspect the node logs and run stop-stu.sh before retrying.\n' >&2
    exit 1
fi
printf '\nStu nodes are initialized. Run test-stu.sh to dispatch orders.\n'
