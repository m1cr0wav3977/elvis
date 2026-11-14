#!/usr/bin/env bash
set -euo pipefail

STU_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
python3 "$STU_DIR/stu_nodes.py" stop
