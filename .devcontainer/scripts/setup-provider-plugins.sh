#!/usr/bin/env bash
set -euo pipefail

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
export PATH="${HOME}/.local/bin:${PATH}:/home/linuxbrew/.linuxbrew/bin"
if command -v python3 >/dev/null; then
    python=python3
else
    python=python3.13
fi
"${python}" "${script_dir}/ensure-agent-workflows.py" "$@"
