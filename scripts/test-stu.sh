#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
missing=()
if [[ -z "${ELVIS_MANAGER1_URL:-}" ]]; then
    missing+=("ELVIS_MANAGER1_URL")
fi
if [[ -z "${ELVIS_MANAGER2_URL:-}" ]]; then
    missing+=("ELVIS_MANAGER2_URL")
fi
if [[ -z "${ELVIS_MANAGER3_URL:-}" ]]; then
    missing+=("ELVIS_MANAGER3_URL")
fi
if [[ -z "${ELVIS_WORKER1_URL:-}" ]]; then
    missing+=("ELVIS_WORKER1_URL")
fi
if [[ -z "${ELVIS_WORKER2_URL:-}" ]]; then
    missing+=("ELVIS_WORKER2_URL")
fi
if [[ -z "${ELVIS_WORKER3_URL:-}" ]]; then
    missing+=("ELVIS_WORKER3_URL")
fi
if ((${#missing[@]})); then
    printf 'Set the following environment variables before running test-stu:\n' >&2
    printf '  %s\n' "${missing[@]}" >&2
    exit 2
fi

python3 "${ROOT_DIR}/scripts/test_demo.py"
printf '\nStu node logs are on the server in ~/www/{manager1,manager2,manager3,worker1,worker2,worker3}.log\n'
