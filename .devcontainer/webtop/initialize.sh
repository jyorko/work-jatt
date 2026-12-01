#!/usr/bin/env bash
set -euo pipefail

checkout=$(cd -- "${1:?Pass the checkout directory}" && pwd -P)
profile=$checkout/.devcontainer/webtop
image=${WORK_JATT_IMAGE:-}
dynamic_ports=${WORK_JATT_DYNAMIC_WEBTOP_PORTS:-}
if [[ -n $image && ! $image =~ ^ghcr\.io/jyorko/work-jatt-prebuild(:latest|@sha256:[a-f0-9]{64})$ ]]; then
  printf 'Invalid Work JATT prebuild image reference\n' >&2
  exit 1
fi

umask 077
settings=$(mktemp "$profile/.env.XXXXXX")
trap 'rm -f -- "$settings"' EXIT

write_image_settings() {
  [[ -n $image ]] || return 0
  printf '\nWORK_JATT_IMAGE=%s\n' "$image"
  if [[ $image == *:latest ]]; then
    printf 'WORK_JATT_PULL_POLICY=always\n'
  fi
}

write_device_defaults() {
  if [[ -d /dev/dri ]]; then
    printf 'WEBTOP_DRM_DEVICE=/dev/dri:/dev/dri\n'
    printf 'WEBTOP_SOFTWARE_RENDERING=0\n'
  fi
}

if [[ -e $profile/.env ]]; then
  # Older profiles predate optional device mappings. Preserve explicit overrides.
  defaults=$(write_device_defaults)
  while IFS= read -r setting; do
    [[ -n $setting ]] || continue
    if ! grep -Eq "^[[:space:]]*${setting%%=*}[[:space:]]*=" "$profile/.env"; then
      printf '\n%s\n' "$setting" >> "$profile/.env"
    fi
  done <<< "$defaults"
  if [[ -n $image || $dynamic_ports == 1 ]]; then
    cp -- "$profile/.env" "$settings"
    if [[ -n $image ]]; then
      sed -i -E '/^[[:space:]]*WORK_JATT_(IMAGE|PULL_POLICY)[[:space:]]*=/d' "$settings"
      write_image_settings >> "$settings"
    fi
    if [[ $dynamic_ports == 1 ]]; then
      sed -i -E '/^[[:space:]]*WEBTOP_(HTTP|HTTPS)_PORT[[:space:]]*=/d' "$settings"
      printf '\nWEBTOP_HTTP_PORT=0\nWEBTOP_HTTPS_PORT=0\n' >> "$settings"
    fi
    mv -- "$settings" "$profile/.env"
  fi
  exit 0
fi
{
  printf 'WEBTOP_PROJECT_NAME=work-jatt-webtop-%s\n' "$(printf '%s' "$checkout" | sha256sum | cut -c1-12)"
  printf 'WEBTOP_WORKSPACE_DIR=%s\n' "$checkout"
  printf 'WEBTOP_PUID=1000\nWEBTOP_PGID=1000\n'
  if [[ $dynamic_ports == 1 ]]; then
    sed -E '/^[[:space:]]*WEBTOP_(HTTP|HTTPS)_PORT[[:space:]]*=/d' "$profile/.env.example"
    printf 'WEBTOP_HTTP_PORT=0\nWEBTOP_HTTPS_PORT=0\n'
  else
    cat "$profile/.env.example"
  fi
  write_image_settings
  write_device_defaults
  # VKMS needs an explicit DRM card; the vgem render node is not a renderer.
  for card in /sys/class/drm/card[0-9]*; do
    case "${card##*/}" in *-*) continue ;; esac
    device=$(readlink -f "$card/device" || true)
    driver=$(readlink -f "$card/device/driver" || true)
    if [[ ${device##*/} == vkms || ${driver##*/} == vkms ]]; then
      printf '\nWEBTOP_RENDER_NODE=/dev/dri/%s\nWEBTOP_SOFTWARE_RENDERING=1\n' "${card##*/}"
      break
    fi
  done
} > "$settings"
# Publish once without overwriting operator settings if two launchers race.
ln "$settings" "$profile/.env" 2>/dev/null || [[ -e $profile/.env ]]
