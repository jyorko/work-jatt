#!/usr/bin/env bash
set -euo pipefail

export PATH="${PATH}:/home/linuxbrew/.linuxbrew/bin"
script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
python="$(command -v python3 || command -v python3.13)"
exec "${python}" "${script_dir}/stage-work-jatt-extension.py"
