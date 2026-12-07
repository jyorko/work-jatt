#!/usr/bin/env bash

t3_environment() {
    local kind status
    if kind="$(systemd-detect-virt --container)"; then
        if [[ "$(id -un)" != vscode ]]; then
            echo 'ERROR: Container setup requires the attached Dev Container as the vscode user.' >&2
            return 1
        fi
        echo container
    else
        status=$?
        if [[ "${status}" -ne 1 || "${kind}" != none ]]; then
            echo 'ERROR: Could not determine whether this is a host or a container.' >&2
            return 1
        fi
        echo host
    fi
}
