#!/usr/bin/env bash
set -euo pipefail

export PATH="${PATH}:/home/linuxbrew/.linuxbrew/bin"
if command -v python3 >/dev/null; then
    python=python3
else
    python=python3.13
fi
exec "${python}" "$(dirname -- "$0")/setup-t3-workspace.py" "$@"
