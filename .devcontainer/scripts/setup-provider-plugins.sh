#!/usr/bin/env bash
set -euo pipefail

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
export PATH="${HOME}/.local/bin:${PATH}:/home/linuxbrew/.linuxbrew/bin"
python="$(command -v python3 || command -v python3.13)"
exec "${python}" "${script_dir}/setup-provider-plugins.py" "$@"
