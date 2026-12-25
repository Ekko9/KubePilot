#!/usr/bin/env bash
set -Eeuo pipefail
ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
command -v python3 >/dev/null 2>&1 || { echo "请先安装 Python 3.6 或更高版本。" >&2; exit 1; }
exec python3 "$ROOT_DIR/scripts/deploy.py" "$@"
