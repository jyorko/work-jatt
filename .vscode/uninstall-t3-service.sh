#!/usr/bin/env bash
set -euo pipefail

fail() {
    echo "ERROR: $*" >&2
    exit 1
}

if [[ $# -ne 2 || ( "$1" != --keep-data && "$1" != --delete-data ) ]]; then
    fail 'Usage: bash .vscode/uninstall-t3-service.sh --keep-data|--delete-data --confirm. No data was removed.'
fi
choice="$1"
if [[ "$2" == --cancel ]]; then
    echo 'Uninstall cancelled; no data was removed.'
    exit 0
fi
[[ "$2" == --confirm ]] || fail 'Uninstall requires explicit confirmation; no data was removed.'

[[ "$(id -u)" -ne 0 ]] || fail 'Run as your normal user, without sudo.'
script_dir="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)"
. "${script_dir}/t3-environment.sh"
mode="$(t3_environment)"
home="$(CDPATH='' cd -- "${HOME}" && pwd -P)"
data_dir="${home}/.t3"
cli="${home}/.local/bin/t3"
config_home="${XDG_CONFIG_HOME:-${home}/.config}"
linger_marker="${config_home}/t3code/host-lingering-enabled"
runtime_dir="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
[[ -z "${T3CODE_HOME:-}" || "${T3CODE_HOME}" == "${data_dir}" ]] || \
    fail 'A custom T3CODE_HOME is set. This command only removes the default ~/.t3 installation.'
[[ ! -L "${data_dir}" ]] || fail '~/.t3 is a symbolic link; remove the intended data manually.'

exec 9>"${runtime_dir}/work-jatt-t3-service.lock"
flock -n 9 || fail 'Another T3 service setup or uninstall is running.'
service_env="$(systemctl --user show t3code.service --property=Environment --value)" || \
    fail 'Cannot inspect the T3 user service. Check the systemd user manager.'
if [[ " ${service_env} " == *' T3CODE_HOME='* && " ${service_env} " != *" T3CODE_HOME=${data_dir} "* ]]; then
    fail 'The service uses a custom T3CODE_HOME. Remove that installation manually.'
fi

echo 'This stops and uninstalls T3 and removes its launcher and service configuration.'
if [[ "${mode}" == host ]]; then
    if [[ -f "${linger_marker}" && ! -L "${linger_marker}" ]]; then
        echo 'It disables lingering enabled by this setup, which can affect other background user services after logout.'
    else
        echo 'Host lingering was not enabled by this setup and will be preserved.'
    fi
else
    echo 'Container lingering remains enabled for the Dev Container runtime.'
fi
if [[ "${choice}" == --delete-data ]]; then
    echo "The confirmed choice permanently deletes ${data_dir}, including worktrees and settings, and service credentials."
else
    echo "Keeping T3 data in ${data_dir} and service credentials; the T3 runtime will be removed."
fi

if [[ "${mode}" == host && -f "${linger_marker}" && ! -L "${linger_marker}" ]]; then
    sudo -A -v || fail 'Sudo authorization is required to disable lingering; nothing was removed.'
fi
if [[ -x "${cli}" ]]; then
    "${cli}" service uninstall
else
    load_state="$(systemctl --user show t3code.service --property=LoadState --value)"
    [[ "${load_state}" == not-found ]] || fail 'T3 launcher is missing but the service still exists; remove the service first.'
fi
active_state="$(systemctl --user show t3code.service --property=ActiveState --value)"
[[ "${active_state}" == inactive || "${active_state}" == failed ]] || \
    fail "The T3 service is still ${active_state:-in an unknown state}; data was not removed."

if [[ "${mode}" == host && -f "${linger_marker}" && ! -L "${linger_marker}" ]]; then
    sudo -A loginctl disable-linger "$(id -un)" || \
        fail 'The T3 service was uninstalled, but disabling its lingering change failed; data was not removed.'
    rm -f -- "${linger_marker}"
fi

if [[ "${choice}" == --delete-data ]]; then
    if [[ -d "${data_dir}" ]]; then
        rm -rf -- "${data_dir}"
    elif [[ -e "${data_dir}" ]]; then
        fail '~/.t3 is not a directory; remove it manually.'
    fi
    rm -f -- "${config_home}/t3code/service.env"
elif [[ -L "${data_dir}/runtime" ]]; then
    rm -f -- "${data_dir}/runtime"
elif [[ -d "${data_dir}/runtime" ]]; then
    rm -rf -- "${data_dir}/runtime"
elif [[ -e "${data_dir}/runtime" ]]; then
    fail 'The T3 runtime is not a directory; remove it manually.'
fi
rm -f -- "${cli}" "${config_home}/systemd/user/t3code.service.d/service-env.conf"
if [[ "${choice}" == --delete-data ]]; then
    echo "PASS: T3 was uninstalled and its default data was removed (${mode})."
else
    echo "PASS: T3 was uninstalled; its data and service credentials were retained (${mode})."
fi
