#!/usr/bin/env bash
set -euo pipefail

STU_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
python3 "$STU_DIR/test_demo.py" orders --stu
printf '\nStu node logs are in:\n  %s/{manager1,manager2,manager3,worker1,worker2,worker3}.log\n' "$STU_DIR"
