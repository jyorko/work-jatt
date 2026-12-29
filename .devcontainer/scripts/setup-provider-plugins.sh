#!/usr/bin/env bash
set -euo pipefail

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# Avoid treating personal settings as project settings when called from $HOME.
cd -- "${script_dir}/../.."
export PATH="${HOME}/.local/bin:${PATH}:/home/linuxbrew/.linuxbrew/bin"
if command -v python3 >/dev/null; then
    python=python3
else
    python=python3.13
fi
"${python}" "${script_dir}/ensure-agent-workflows.py" "$@"

# Register the endpoint first. The tester checkout can arrive later with a Josh Room.
if [[ $# == 0 || ${1:-} == --rollback ]]; then
    /bin/bash "${script_dir}/setup-nrt-tester.sh" "$@"
fi
