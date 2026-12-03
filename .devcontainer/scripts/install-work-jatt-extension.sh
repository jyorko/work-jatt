#!/usr/bin/env bash
set -euo pipefail

export PATH="${PATH}:/home/linuxbrew/.linuxbrew/bin"
script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
python="$(command -v python3 || command -v python3.13)"
package="${script_dir}/../../.vscode/work-jatt-extension/package.json"
expected="$("${python}" -c 'import json, sys; print("jyorko.work-jatt@" + json.load(open(sys.argv[1]))["version"])' "${package}")"

for editor in code code-insiders; do
    command -v "${editor}" >/dev/null || continue
    if ! installed="$("${editor}" --list-extensions --show-versions)"; then
        continue
    fi
    if grep -Fxiq -- "${expected}" <<< "${installed}"; then
        exit 0
    fi
    /bin/bash "${script_dir}/stage-work-jatt-extension.sh"
    if "${editor}" --install-extension "${HOME}/.cache/work-jatt/work-jatt.vsix" --force &&
        installed="$("${editor}" --list-extensions --show-versions)" &&
        grep -Fxiq -- "${expected}" <<< "${installed}"; then
        exit 0
    fi
done
echo "Could not verify ${expected} through the VS Code remote CLI." >&2
exit 1
