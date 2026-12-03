#!/usr/bin/env bash
set -euo pipefail

export PATH="${HOME}/.local/bin:${PATH}"
claude_cli="${HOME}/.local/bin/claude"

if [[ ! -x "${claude_cli}" || "$(readlink -f -- "${claude_cli}")" == */Cellar/* ]]; then
    echo '==> Installing the latest native Claude Code'
    installer="$(mktemp "${TMPDIR:-/tmp}/work-jatt-claude-install.XXXXXX")"
    trap 'rm -f -- "${installer}"' EXIT
    curl --fail --silent --show-error --location --output "${installer}" https://claude.ai/install.sh
    /bin/bash "${installer}" latest
fi

"${claude_cli}" --version || {
    echo 'ERROR: Claude Code could not run from ~/.local/bin.' >&2
    exit 1
}
