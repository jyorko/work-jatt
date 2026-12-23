#!/usr/bin/env python3
"""Interactive Harvester pre-baked VM image builder for VS Code and CLI.

Dynamically discovers Harvester connection settings (from Devsy contexts or local
kubeconfigs), available Harvester VirtualMachineImages, cloud-init templates,
and VM networks. Boots a small temporary builder VM, lets cloud-init finish,
seals the guest for reuse, exports the root volume as a new Harvester
VirtualMachineImage, cleans up all temporary resources, and optionally points
Devsy Harvester context(s) at the new pre-baked image.
"""
from __future__ import annotations

import argparse
import base64
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import time
from typing import Any

DNS1123_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
QUANTITY_RE = re.compile(r"^([0-9]+(?:\.[0-9]+)?)(Ki|Mi|Gi|Ti|K|M|G|T)?$")
IPV4_RE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")


def use_color() -> bool:
    return sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def style(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if use_color() else text


def bold(text: str) -> str:
    return style(text, "1")


def dim(text: str) -> str:
    return style(text, "2")


def cyan(text: str) -> str:
    return style(text, "36")


def green(text: str) -> str:
    return style(text, "32")


def yellow(text: str) -> str:
    return style(text, "33")


def red(text: str) -> str:
    return style(text, "31")


def banner(title: str) -> None:
    line = "=" * 68
    print(f"\n{cyan(line)}\n{bold(title)}\n{cyan(line)}")


def step_header(index: int, total: int, title: str) -> None:
    print(f"\n{cyan(f'[{index}/{total}]')} {bold(title)}")


@dataclass
class DevsyHarvesterContext:
    name: str
    is_default: bool
    single_machine: bool
    kubeconfig: str
    kube_context: str
    vm_namespace: str
    image_namespace: str
    network: str
    cloud_init_template: str
    cloud_init_profile: str
    ssh_user: str
    ssh_port: str
    ssh_flags: str
    ssh_public_key: str
    current_image: str
    kubectl_path: str
    storage_class: str


@dataclass
class KubeTarget:
    kubeconfig: str
    context: str
    label: str
    devsy_context: DevsyHarvesterContext | None = None


@dataclass
class HarvesterImage:
    namespace: str
    name: str
    display_name: str
    os_type: str
    image_type: str
    storage_class: str
    target_storage_class: str
    storage_class_params: dict[str, str]
    size_bytes: int
    virtual_size_bytes: int
    imported: bool
    age: str

    @property
    def ref(self) -> str:
        return f"{self.namespace}/{self.name}"

    @property
    def is_iso(self) -> bool:
        return self.image_type.lower() == "iso" or self.display_name.lower().endswith(".iso")


@dataclass
class BakePlan:
    kubectl_bin: str
    kubeconfig: str
    kube_context: str
    vm_namespace: str
    image_namespace: str
    base_image: HarvesterImage
    output_image_name: str
    output_storage_class: str
    output_storage_params: dict[str, str]
    cloud_init_template: str
    network: str
    cpu: int
    memory: str
    disk: str
    ssh_user: str
    ssh_port: str
    ssh_flags: list[str]
    ssh_public_key: str
    builder_vm_name: str
    update_devsy_contexts: list[DevsyHarvesterContext] = field(default_factory=list)
    ready_timeout_seconds: int = 900
    export_timeout_seconds: int = 600


def run_cmd(
    cmd: list[str],
    *,
    env: dict[str, str] | None = None,
    input_text: str | None = None,
    capture: bool = True,
    check: bool = True,
    timeout: int | None = None,
) -> subprocess.CompletedProcess[str]:
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    return subprocess.run(
        cmd,
        input=input_text,
        text=True,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
        env=merged_env,
        check=check,
        timeout=timeout,
    )


def kubectl_cmd(kubectl_bin: str, kubeconfig: str, kube_context: str, *args: str) -> list[str]:
    cmd = [kubectl_bin]
    if kubeconfig:
        cmd.extend(["--kubeconfig", kubeconfig])
    if kube_context:
        cmd.extend(["--context", kube_context])
    cmd.extend(args)
    return cmd


def kubectl_json(
    kubectl_bin: str,
    kubeconfig: str,
    kube_context: str,
    *args: str,
    timeout: int = 20,
) -> Any:
    proc = run_cmd(
        kubectl_cmd(kubectl_bin, kubeconfig, kube_context, *args, "-o", "json"),
        timeout=timeout,
    )
    return json.loads(proc.stdout)


def format_bytes(num_bytes: int) -> str:
    if num_bytes <= 0:
        return "-"
    units = ("B", "KiB", "MiB", "GiB", "TiB")
    value = float(num_bytes)
    for unit in units:
        if value < 1024.0 or unit == units[-1]:
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024.0
    return f"{num_bytes} B"


def format_age(timestamp: str) -> str:
    if not timestamp:
        return "-"
    try:
        created = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        delta = max(0, int((datetime.now(timezone.utc) - created).total_seconds()))
    except ValueError:
        return "-"
    if delta < 60:
        return f"{delta}s"
    if delta < 3600:
        return f"{delta // 60}m"
    if delta < 86400:
        return f"{delta // 3600}h"
    return f"{delta // 86400}d"


def parse_quantity_bytes(raw: str) -> int | None:
    match = QUANTITY_RE.match(raw.strip())
    if not match:
        return None
    value = float(match.group(1))
    unit = match.group(2) or ""
    multipliers = {
        "": 1,
        "K": 1000,
        "M": 1000**2,
        "G": 1000**3,
        "T": 1000**4,
        "Ki": 1024,
        "Mi": 1024**2,
        "Gi": 1024**3,
        "Ti": 1024**4,
    }
    return int(value * multipliers[unit])


def sanitize_dns1123(raw: str) -> str:
    cleaned = re.sub(r"[^a-z0-9-]+", "-", raw.lower()).strip("-")
    cleaned = re.sub(r"-{2,}", "-", cleaned)
    return cleaned[:63].strip("-")


def suggest_output_name(base_image: HarvesterImage, existing_names: set[str]) -> str:
    base = sanitize_dns1123(base_image.display_name or base_image.name) or "harvester-image"
    # Avoid stacking -prebaked-YYYYMMDD repeatedly when refreshing an already-baked image.
    base = re.sub(r"(?:-prebaked)?(?:-\d{8})?(?:-v\d+)?$", "", base).strip("-") or base
    stamp = datetime.now().strftime("%Y%m%d")
    candidate = sanitize_dns1123(f"{base}-prebaked-{stamp}")
    if candidate not in existing_names:
        return candidate
    for suffix in range(2, 100):
        numbered = sanitize_dns1123(f"{base}-prebaked-{stamp}-v{suffix}")
        if numbered not in existing_names:
            return numbered
    return sanitize_dns1123(f"{base}-prebaked-{secrets.token_hex(3)}")


def min_disk_gib(image: HarvesterImage) -> int:
    basis = max(image.virtual_size_bytes, image.size_bytes)
    if basis <= 0:
        return 10
    needed = math.ceil(basis / (1024**3)) + 2
    return max(10, needed)


def split_ns_name(ref: str, default_ns: str) -> tuple[str, str]:
    if "/" in ref:
        ns, name = ref.split("/", 1)
        return ns.strip() or default_ns, name.strip()
    return default_ns, ref.strip()


def discover_devsy_harvester_contexts() -> list[DevsyHarvesterContext]:
    if not shutil.which("devsy"):
        return []
    try:
        ctx_proc = run_cmd(["devsy", "context", "list", "--result-format", "json"], timeout=15)
        contexts = json.loads(ctx_proc.stdout)
    except (subprocess.SubprocessError, json.JSONDecodeError, OSError):
        return []
    if not isinstance(contexts, list):
        return []

    found: list[DevsyHarvesterContext] = []
    for entry in contexts:
        ctx_name = entry.get("name")
        if not ctx_name:
            continue
        try:
            prov_proc = run_cmd(
                ["devsy", "--context", ctx_name, "provider", "list", "--result-format", "json"],
                timeout=15,
            )
            providers = json.loads(prov_proc.stdout)
        except (subprocess.SubprocessError, json.JSONDecodeError, OSError):
            continue
        harvester = providers.get("harvester") if isinstance(providers, dict) else None
        if not isinstance(harvester, dict):
            continue
        state = harvester.get("state") or {}
        options = state.get("options") or {}

        def opt(key: str, default: str = "") -> str:
            item = options.get(key)
            if isinstance(item, dict) and item.get("value"):
                return str(item["value"]).strip()
            return default

        kubeconfig = opt("KUBECONFIG")
        if not kubeconfig and not state.get("initialized"):
            continue
        found.append(
            DevsyHarvesterContext(
                name=ctx_name,
                is_default=bool(entry.get("default")),
                single_machine=bool(state.get("singleMachine")),
                kubeconfig=kubeconfig,
                kube_context=opt("HARVESTER_CONTEXT"),
                vm_namespace=opt("HARVESTER_NAMESPACE", "default"),
                image_namespace=opt("HARVESTER_IMAGE_NAMESPACE", "harvester-public"),
                network=opt("HARVESTER_NETWORK"),
                cloud_init_template=opt("HARVESTER_CLOUD_INIT_TEMPLATE"),
                cloud_init_profile=opt("HARVESTER_CLOUD_INIT_PROFILE"),
                ssh_user=opt("HARVESTER_SSH_USER", "ubuntu"),
                ssh_port=opt("HARVESTER_SSH_PORT", "22"),
                ssh_flags=opt("HARVESTER_SSH_FLAGS"),
                ssh_public_key=opt("HARVESTER_SSH_PUBLIC_KEY"),
                current_image=opt("HARVESTER_IMAGE_CHOICE") or opt("HARVESTER_IMAGE_PIN"),
                kubectl_path=opt("HARVESTER_KUBECTL_PATH"),
                storage_class=opt("HARVESTER_STORAGE_CLASS"),
            )
        )
    # Put the active/default Devsy context first.
    found.sort(key=lambda item: (not item.is_default, item.name))
    return found


def discover_kubeconfig_files() -> list[Path]:
    candidates: list[Path] = []
    seen: set[Path] = set()

    def add(path: Path) -> None:
        try:
            resolved = path.expanduser().resolve()
        except OSError:
            return
        if resolved.is_file() and resolved not in seen:
            seen.add(resolved)
            candidates.append(resolved)

    env_kc = os.environ.get("KUBECONFIG", "")
    for part in env_kc.split(os.pathsep):
        if part.strip():
            add(Path(part.strip()))

    kube_dir = Path.home() / ".kube"
    if kube_dir.is_dir():
        add(kube_dir / "config")
        for pattern in ("*.yaml", "*.yml", "*.kubeconfig"):
            for path in sorted(kube_dir.glob(pattern)):
                add(path)
    return candidates


def discover_kubectl_contexts(kubectl_bin: str) -> list[KubeTarget]:
    targets: list[KubeTarget] = []
    seen: set[tuple[str, str]] = set()
    for kc_path in discover_kubeconfig_files():
        try:
            proc = run_cmd(
                [kubectl_bin, "--kubeconfig", str(kc_path), "config", "get-contexts", "-o", "name"],
                timeout=8,
            )
        except (subprocess.SubprocessError, OSError):
            continue
        for line in proc.stdout.splitlines():
            ctx = line.strip()
            if not ctx:
                continue
            key = (str(kc_path), ctx)
            if key in seen:
                continue
            seen.add(key)
            targets.append(
                KubeTarget(
                    kubeconfig=str(kc_path),
                    context=ctx,
                    label=f"kubectl: {ctx} ({kc_path.name})",
                )
            )
    return targets


def verify_harvester_cluster(kubectl_bin: str, kubeconfig: str, kube_context: str) -> None:
    try:
        run_cmd(
            kubectl_cmd(kubectl_bin, kubeconfig, kube_context, "get", "crd", "virtualmachineimages.harvesterhci.io"),
            timeout=15,
        )
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or "").strip()
        raise RuntimeError(
            f"Cluster does not expose Harvester VirtualMachineImage CRDs "
            f"(kubeconfig={kubeconfig or 'default'}, context={kube_context or 'current'}): {detail}"
        ) from exc


def list_harvester_images(
    kubectl_bin: str,
    kubeconfig: str,
    kube_context: str,
    namespace: str,
) -> list[HarvesterImage]:
    args = ["get", "virtualmachineimages.harvesterhci.io"]
    if namespace == "*":
        args.append("-A")
    else:
        args.extend(["-n", namespace])
    data = kubectl_json(kubectl_bin, kubeconfig, kube_context, *args)
    images: list[HarvesterImage] = []
    for item in data.get("items") or []:
        meta = item.get("metadata") or {}
        spec = item.get("spec") or {}
        status = item.get("status") or {}
        labels = meta.get("labels") or {}
        annotations = meta.get("annotations") or {}
        conditions = status.get("conditions") or []
        imported = any(
            c.get("type") == "Imported" and str(c.get("status")).lower() == "true"
            for c in conditions
        )
        images.append(
            HarvesterImage(
                namespace=meta.get("namespace") or (namespace if namespace != "*" else "default"),
                name=meta.get("name") or "",
                display_name=spec.get("displayName") or labels.get("harvesterhci.io/imageDisplayName") or meta.get("name") or "",
                os_type=labels.get("harvesterhci.io/os-type") or "-",
                image_type=labels.get("harvesterhci.io/image-type") or "raw_qcow2",
                storage_class=status.get("storageClassName") or "",
                target_storage_class=spec.get("targetStorageClassName") or annotations.get("harvesterhci.io/storageClassName") or "",
                storage_class_params=dict(spec.get("storageClassParameters") or {}),
                size_bytes=int(status.get("size") or 0),
                virtual_size_bytes=int(status.get("virtualSize") or 0),
                imported=imported,
                age=format_age(meta.get("creationTimestamp") or ""),
            )
        )
    images.sort(key=lambda img: (img.is_iso, not img.imported, img.display_name.lower(), img.ref))
    return images


def list_cloud_init_templates(
    kubectl_bin: str,
    kubeconfig: str,
    kube_context: str,
    namespace: str,
) -> list[str]:
    try:
        data = kubectl_json(
            kubectl_bin,
            kubeconfig,
            kube_context,
            "get",
            "configmaps",
            "-n",
            namespace,
            "-l",
            "harvesterhci.io/cloud-init-template=user",
        )
    except (subprocess.SubprocessError, json.JSONDecodeError):
        return []
    refs = []
    for item in data.get("items") or []:
        meta = item.get("metadata") or {}
        cm_data = item.get("data") or {}
        if meta.get("name") and cm_data.get("cloudInit"):
            refs.append(f"{meta.get('namespace', namespace)}/{meta['name']}")
    return sorted(refs)


def list_vm_networks(
    kubectl_bin: str,
    kubeconfig: str,
    kube_context: str,
    namespace: str,
) -> list[str]:
    try:
        data = kubectl_json(
            kubectl_bin,
            kubeconfig,
            kube_context,
            "get",
            "network-attachment-definitions.k8s.cni.cncf.io",
            "-n",
            namespace,
        )
    except (subprocess.SubprocessError, json.JSONDecodeError):
        return []
    nets = []
    for item in data.get("items") or []:
        meta = item.get("metadata") or {}
        if meta.get("name"):
            nets.append(f"{meta.get('namespace', namespace)}/{meta['name']}")
    return sorted(nets)


def discover_default_storage_class(
    kubectl_bin: str,
    kubeconfig: str,
    kube_context: str,
) -> str:
    try:
        data = kubectl_json(kubectl_bin, kubeconfig, kube_context, "get", "storageclasses")
    except (subprocess.SubprocessError, json.JSONDecodeError):
        return "harvester-longhorn"
    items = data.get("items") or []
    for item in items:
        ann = (item.get("metadata") or {}).get("annotations") or {}
        if ann.get("storageclass.kubernetes.io/is-default-class") == "true":
            return item["metadata"]["name"]
    for item in items:
        name = (item.get("metadata") or {}).get("name", "")
        if "longhorn" in name and not name.startswith("lh-"):
            return name
    return items[0]["metadata"]["name"] if items else "harvester-longhorn"


def read_cloud_init_template(
    kubectl_bin: str,
    kubeconfig: str,
    kube_context: str,
    template_ref: str,
    default_ns: str,
) -> str:
    ns, name = split_ns_name(template_ref, default_ns)
    cm = kubectl_json(kubectl_bin, kubeconfig, kube_context, "get", "configmap", name, "-n", ns)
    content = (cm.get("data") or {}).get("cloudInit") or ""
    if not content.strip():
        raise RuntimeError(f"Cloud-init ConfigMap {ns}/{name} has no data.cloudInit content.")
    return content


def prompt_text(prompt: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    while True:
        try:
            answer = input(f"{prompt}{suffix}: ").strip()
        except EOFError as exc:
            raise RuntimeError("Interactive input aborted (EOF).") from exc
        if answer:
            return answer
        if default:
            return default


def prompt_yes_no(prompt: str, default: bool = True) -> bool:
    hint = "Y/n" if default else "y/N"
    while True:
        try:
            answer = input(f"{prompt} [{hint}]: ").strip().lower()
        except EOFError as exc:
            raise RuntimeError("Interactive input aborted (EOF).") from exc
        if not answer:
            return default
        if answer in ("y", "yes"):
            return True
        if answer in ("n", "no"):
            return False
        print("Please answer y or n.")


def prompt_choice(prompt: str, labels: list[str], default_index: int = 0) -> int:
    if not labels:
        raise RuntimeError(f"No options available for: {prompt}")
    for idx, label in enumerate(labels, start=1):
        marker = cyan("*") if idx - 1 == default_index else " "
        print(f"  {marker} {bold(str(idx)):>2}) {label}")
    while True:
        raw = prompt_text(prompt, str(default_index + 1))
        if raw.isdigit():
            picked = int(raw)
            if 1 <= picked <= len(labels):
                return picked - 1
        print(f"Please enter a number between 1 and {len(labels)}.")


def build_pvc_manifest(plan: BakePlan) -> dict[str, Any]:
    if not plan.base_image.storage_class:
        raise RuntimeError(f"Base image {plan.base_image.ref} has no status.storageClassName.")
    return {
        "apiVersion": "v1",
        "kind": "PersistentVolumeClaim",
        "metadata": {
            "name": f"{plan.builder_vm_name}-rootdisk",
            "namespace": plan.vm_namespace,
            "annotations": {"harvesterhci.io/imageId": plan.base_image.ref},
            "labels": {
                "app.kubernetes.io/managed-by": "harvester-image-baker",
                "devsy.sh/provider": "harvester",
                "devsy.sh/machine-id": plan.builder_vm_name,
            },
        },
        "spec": {
            "accessModes": ["ReadWriteMany"],
            "volumeMode": "Block",
            "storageClassName": plan.base_image.storage_class,
            "resources": {"requests": {"storage": plan.disk}},
        },
    }


def build_cloud_init_secret(plan: BakePlan, user_data: str) -> dict[str, Any]:
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {
            "name": f"{plan.builder_vm_name}-cloudinit",
            "namespace": plan.vm_namespace,
            "labels": {
                "app.kubernetes.io/managed-by": "harvester-image-baker",
                "devsy.sh/machine-id": plan.builder_vm_name,
            },
        },
        "type": "Opaque",
        "data": {"userdata": base64.b64encode(user_data.encode("utf-8")).decode("ascii")},
    }


def build_vm_manifest(plan: BakePlan, user_data: str, use_secret: bool) -> dict[str, Any]:
    disks: list[dict[str, Any]] = [{"name": "rootdisk", "disk": {"bus": "virtio"}}]
    volumes: list[dict[str, Any]] = [
        {"name": "rootdisk", "persistentVolumeClaim": {"claimName": f"{plan.builder_vm_name}-rootdisk"}}
    ]
    if user_data:
        disks.append({"name": "cloudinit", "disk": {"bus": "virtio"}})
        if use_secret:
            cloudinit_vol: dict[str, Any] = {
                "secretRef": {"name": f"{plan.builder_vm_name}-cloudinit"}
            }
        else:
            cloudinit_vol = {"userData": user_data}
        volumes.append({"name": "cloudinit", "cloudInitNoCloud": cloudinit_vol})

    network_spec: dict[str, Any] = (
        {"name": "default", "multus": {"networkName": plan.network}}
        if plan.network
        else {"name": "default", "pod": {}}
    )
    return {
        "apiVersion": "kubevirt.io/v1",
        "kind": "VirtualMachine",
        "metadata": {
            "name": plan.builder_vm_name,
            "namespace": plan.vm_namespace,
            "labels": {
                "app.kubernetes.io/managed-by": "harvester-image-baker",
                "devsy.sh/provider": "harvester",
                "devsy.sh/machine-id": plan.builder_vm_name,
            },
        },
        "spec": {
            "runStrategy": "RerunOnFailure",
            "template": {
                "metadata": {
                    "labels": {
                        "app.kubernetes.io/managed-by": "harvester-image-baker",
                        "devsy.sh/provider": "harvester",
                        "devsy.sh/machine-id": plan.builder_vm_name,
                    }
                },
                "spec": {
                    "domain": {
                        "cpu": {"cores": plan.cpu},
                        "memory": {"guest": plan.memory},
                        "resources": {
                            "requests": {"memory": plan.memory},
                            "limits": {"memory": plan.memory},
                        },
                        "devices": {
                            "disks": disks,
                            "interfaces": [{"name": "default"}],
                        },
                    },
                    "networks": [network_spec],
                    "volumes": volumes,
                },
            },
        },
    }


def build_export_image_manifest(plan: BakePlan) -> dict[str, Any]:
    labels: dict[str, str] = {}
    if plan.base_image.os_type and plan.base_image.os_type != "-":
        labels["harvesterhci.io/os-type"] = plan.base_image.os_type
    storage_params = dict(plan.output_storage_params) if plan.output_storage_params else {
        "encrypted": "false",
        "migratable": "true",
        "numberOfReplicas": "1",
        "staleReplicaTimeout": "30",
    }
    return {
        "apiVersion": "harvesterhci.io/v1beta1",
        "kind": "VirtualMachineImage",
        "metadata": {
            "name": plan.output_image_name,
            "namespace": plan.image_namespace,
            "annotations": {"harvesterhci.io/storageClassName": plan.output_storage_class},
            "labels": labels,
        },
        "spec": {
            "backend": "backingimage",
            "displayName": plan.output_image_name,
            "sourceType": "export-from-volume",
            "pvcName": f"{plan.builder_vm_name}-rootdisk",
            "pvcNamespace": plan.vm_namespace,
            "targetStorageClassName": plan.output_storage_class,
            "storageClassParameters": storage_params,
        },
    }


def build_guest_seal_script() -> str:
    """Return a distro-agnostic shell script that waits for setup and seals the VM."""
    return r"""
set -eu
echo "Waiting for cloud-init to finish..."
if command -v cloud-init >/dev/null 2>&1; then
  sudo cloud-init status --wait || true
fi

echo "Waiting for any background package managers..."
for _ in $(seq 1 180); do
  if pgrep -x apt-get >/dev/null 2>&1 || pgrep -x dpkg >/dev/null 2>&1 || \
     pgrep -x dnf >/dev/null 2>&1 || pgrep -x yum >/dev/null 2>&1 || \
     pgrep -x zypper >/dev/null 2>&1; then
    sleep 1
  else
    break
  fi
done

echo "=== Installed summary ==="
command -v docker >/dev/null 2>&1 && docker --version || true
command -v docker >/dev/null 2>&1 && docker compose version 2>/dev/null || true
command -v docker >/dev/null 2>&1 && docker buildx version 2>/dev/null || true
command -v qemu-ga >/dev/null 2>&1 && echo "qemu-ga: $(command -v qemu-ga)" || true
df -h /

echo "=== Sealing guest for image export ==="
for svc in qemu-guest-agent docker; do
  if systemctl list-unit-files "${svc}.service" >/dev/null 2>&1; then
    sudo systemctl enable "${svc}.service" >/dev/null 2>&1 || true
  fi
done
sudo systemctl stop docker docker.socket containerd >/dev/null 2>&1 || true

if command -v apt-get >/dev/null 2>&1; then
  sudo apt-get clean || true
  sudo rm -rf /var/lib/apt/lists/*
elif command -v dnf >/dev/null 2>&1; then
  sudo dnf clean all || true
elif command -v yum >/dev/null 2>&1; then
  sudo yum clean all || true
elif command -v zypper >/dev/null 2>&1; then
  sudo zypper clean --all || true
fi

sudo rm -rf /etc/ssh/ssh_host_* /etc/docker/key.json /var/log/cloud-init*.log /tmp/*
sudo rm -f /root/.ssh/authorized_keys "$HOME/.ssh/authorized_keys"
if command -v cloud-init >/dev/null 2>&1; then
  sudo cloud-init clean --logs --machine-id
fi
sudo truncate -s 0 /etc/machine-id
sudo rm -f /var/lib/dbus/machine-id
sudo sync
echo "Guest sealed cleanly."
""".strip()


def ssh_base_args(plan: BakePlan, host: str) -> list[str]:
    return [
        "ssh",
        "-p",
        str(plan.ssh_port),
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=5",
        "-o",
        "StrictHostKeyChecking=no",
        "-o",
        "UserKnownHostsFile=/dev/null",
        "-o",
        "LogLevel=ERROR",
        *plan.ssh_flags,
        f"{plan.ssh_user}@{host}",
    ]


def wait_for_vmi_ip(plan: BakePlan) -> str:
    deadline = time.monotonic() + plan.ready_timeout_seconds
    last_phase = ""
    while time.monotonic() < deadline:
        try:
            vm = kubectl_json(
                plan.kubectl_bin,
                plan.kubeconfig,
                plan.kube_context,
                "get",
                "virtualmachine.kubevirt.io",
                plan.builder_vm_name,
                "-n",
                plan.vm_namespace,
            )
            phase = (vm.get("status") or {}).get("printableStatus") or ""
            if phase and phase != last_phase:
                print(f"  VM state: {phase}", flush=True)
                last_phase = phase
        except (subprocess.SubprocessError, json.JSONDecodeError):
            pass

        try:
            vmi = kubectl_json(
                plan.kubectl_bin,
                plan.kubeconfig,
                plan.kube_context,
                "get",
                "virtualmachineinstance.kubevirt.io",
                plan.builder_vm_name,
                "-n",
                plan.vm_namespace,
            )
            interfaces = (vmi.get("status") or {}).get("interfaces") or []
            for iface in interfaces:
                for candidate in [iface.get("ipAddress"), *(iface.get("ipAddresses") or [])]:
                    if isinstance(candidate, str) and IPV4_RE.match(candidate.strip()):
                        return candidate.strip()
        except (subprocess.SubprocessError, json.JSONDecodeError):
            pass
        time.sleep(2)
    raise RuntimeError(
        f"Timed out after {plan.ready_timeout_seconds}s waiting for guest IP on VM {plan.builder_vm_name}. "
        "Verify that the selected network provides DHCP and the base image or cloud-init starts qemu-guest-agent."
    )


def wait_for_ssh(plan: BakePlan, host: str) -> None:
    deadline = time.monotonic() + plan.ready_timeout_seconds
    while time.monotonic() < deadline:
        proc = run_cmd(
            [*ssh_base_args(plan, host), "true"],
            check=False,
            timeout=12,
        )
        if proc.returncode == 0:
            return
        time.sleep(2)
    raise RuntimeError(
        f"Timed out waiting for SSH on {plan.ssh_user}@{host}:{plan.ssh_port}. "
        "Check SSH user, key flags, and network reachability."
    )


def stop_vm_and_wait(plan: BakePlan, timeout_seconds: int = 180) -> None:
    patch = json.dumps({"spec": {"runStrategy": "Halted"}})
    run_cmd(
        kubectl_cmd(
            plan.kubectl_bin,
            plan.kubeconfig,
            plan.kube_context,
            "patch",
            "virtualmachine.kubevirt.io",
            plan.builder_vm_name,
            "-n",
            plan.vm_namespace,
            "--type=merge",
            "-p",
            patch,
        ),
        timeout=20,
    )
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        vm = kubectl_json(
            plan.kubectl_bin,
            plan.kubeconfig,
            plan.kube_context,
            "get",
            "virtualmachine.kubevirt.io",
            plan.builder_vm_name,
            "-n",
            plan.vm_namespace,
        )
        phase = str((vm.get("status") or {}).get("printableStatus") or "").lower()
        ready = bool((vm.get("status") or {}).get("ready"))
        if phase in ("stopped", "halted") and not ready:
            return
        time.sleep(2)
    raise RuntimeError(f"Timed out waiting for builder VM {plan.builder_vm_name} to stop.")


def wait_for_image_export(plan: BakePlan) -> dict[str, Any]:
    deadline = time.monotonic() + plan.export_timeout_seconds
    last_progress = -1
    while time.monotonic() < deadline:
        img = kubectl_json(
            plan.kubectl_bin,
            plan.kubeconfig,
            plan.kube_context,
            "get",
            "virtualmachineimages.harvesterhci.io",
            plan.output_image_name,
            "-n",
            plan.image_namespace,
        )
        status = img.get("status") or {}
        progress = int(status.get("progress") or 0)
        conditions = status.get("conditions") or []
        imported_cond = next((c for c in conditions if c.get("type") == "Imported"), None)
        if progress != last_progress:
            reason = imported_cond.get("reason", "") if imported_cond else ""
            print(f"  Export progress: {progress}% {dim(reason)}", flush=True)
            last_progress = progress
        if imported_cond:
            cond_status = str(imported_cond.get("status", "")).lower()
            if cond_status == "true" and progress >= 100:
                return img
            if cond_status == "false" and imported_cond.get("reason") not in ("", "Importing"):
                raise RuntimeError(
                    f"Image export failed: {imported_cond.get('reason')}: {imported_cond.get('message')}"
                )
        time.sleep(2)
    raise RuntimeError(
        f"Timed out after {plan.export_timeout_seconds}s waiting for VirtualMachineImage "
        f"{plan.image_namespace}/{plan.output_image_name} to finish importing."
    )


def cleanup_builder_resources(plan: BakePlan, *, delete_secret: bool) -> None:
    print(f"\n{dim('Cleaning up temporary builder resources...')}", flush=True)
    # Delete VM first so the volume detaches before PVC deletion.
    run_cmd(
        kubectl_cmd(
            plan.kubectl_bin,
            plan.kubeconfig,
            plan.kube_context,
            "delete",
            "virtualmachine.kubevirt.io",
            plan.builder_vm_name,
            "-n",
            plan.vm_namespace,
            "--ignore-not-found=true",
            "--wait=true",
            "--timeout=120s",
        ),
        check=False,
        timeout=135,
    )
    run_cmd(
        kubectl_cmd(
            plan.kubectl_bin,
            plan.kubeconfig,
            plan.kube_context,
            "delete",
            "pvc",
            f"{plan.builder_vm_name}-rootdisk",
            "-n",
            plan.vm_namespace,
            "--ignore-not-found=true",
            "--wait=true",
            "--timeout=120s",
        ),
        check=False,
        timeout=135,
    )
    if delete_secret:
        run_cmd(
            kubectl_cmd(
                plan.kubectl_bin,
                plan.kubeconfig,
                plan.kube_context,
                "delete",
                "secret",
                f"{plan.builder_vm_name}-cloudinit",
                "-n",
                plan.vm_namespace,
                "--ignore-not-found=true",
            ),
            check=False,
            timeout=30,
        )


def resolve_user_data(plan: BakePlan) -> str:
    if plan.cloud_init_template:
        return read_cloud_init_template(
            plan.kubectl_bin,
            plan.kubeconfig,
            plan.kube_context,
            plan.cloud_init_template,
            plan.vm_namespace,
        )
    if plan.ssh_public_key:
        return (
            "#cloud-config\n"
            "users:\n"
            f"  - name: {plan.ssh_user}\n"
            "    sudo: ALL=(ALL) NOPASSWD:ALL\n"
            "    shell: /bin/bash\n"
            "    ssh_authorized_keys:\n"
            f"      - {plan.ssh_public_key}\n"
        )
    return ""


def update_devsy_contexts(plan: BakePlan, original_default_context: str = "") -> None:
    new_ref = f"{plan.image_namespace}/{plan.output_image_name}"
    for ctx in plan.update_devsy_contexts:
        cmd = [
            "devsy",
            "--context",
            ctx.name,
            "provider",
            "set",
            "harvester",
            "-o",
            f"HARVESTER_IMAGE_CHOICE={new_ref}",
        ]
        if ctx.single_machine:
            cmd.append("--single-machine")
        print(f"  Updating Devsy context {bold(ctx.name)} -> {green(new_ref)}", flush=True)
        run_cmd(cmd, capture=False, timeout=60)
    if original_default_context:
        run_cmd(["devsy", "context", "use", original_default_context], check=False, timeout=15)


def execute_bake(plan: BakePlan) -> None:
    total_steps = 5 if plan.update_devsy_contexts else 4
    user_data = resolve_user_data(plan)
    use_secret = len(user_data.encode("utf-8")) > 2048

    interrupted = False

    def handle_signal(signum: int, _frame: Any) -> None:
        nonlocal interrupted
        interrupted = True
        raise KeyboardInterrupt(f"Received signal {signum}")

    prev_int = signal.signal(signal.SIGINT, handle_signal)
    prev_term = signal.signal(signal.SIGTERM, handle_signal)
    started = time.monotonic()
    try:
        step_header(1, total_steps, f"Booting temporary builder VM ({plan.builder_vm_name})")
        pvc_json = json.dumps(build_pvc_manifest(plan))
        run_cmd(
            kubectl_cmd(plan.kubectl_bin, plan.kubeconfig, plan.kube_context, "create", "-f", "-"),
            input_text=pvc_json,
            timeout=30,
        )
        if user_data and use_secret:
            secret_json = json.dumps(build_cloud_init_secret(plan, user_data))
            run_cmd(
                kubectl_cmd(plan.kubectl_bin, plan.kubeconfig, plan.kube_context, "create", "-f", "-"),
                input_text=secret_json,
                timeout=30,
            )
        vm_json = json.dumps(build_vm_manifest(plan, user_data, use_secret))
        run_cmd(
            kubectl_cmd(plan.kubectl_bin, plan.kubeconfig, plan.kube_context, "create", "-f", "-"),
            input_text=vm_json,
            timeout=30,
        )
        guest_ip = wait_for_vmi_ip(plan)
        print(f"  Guest IP acquired: {green(guest_ip)}", flush=True)
        wait_for_ssh(plan, guest_ip)
        print(f"  SSH connected ({plan.ssh_user}@{guest_ip}:{plan.ssh_port})", flush=True)

        step_header(2, total_steps, "Waiting for cloud-init and sealing guest image")
        seal_cmd = [*ssh_base_args(plan, guest_ip), "sh", "-s"]
        run_cmd(seal_cmd, input_text=build_guest_seal_script(), capture=False, timeout=plan.ready_timeout_seconds)
        print("  Stopping builder VM cleanly...", flush=True)
        stop_vm_and_wait(plan)
        print(f"  Builder VM stopped cleanly.", flush=True)

        step_header(
            3,
            total_steps,
            f"Exporting volume to Harvester image ({plan.image_namespace}/{plan.output_image_name})",
        )
        export_json = json.dumps(build_export_image_manifest(plan))
        run_cmd(
            kubectl_cmd(plan.kubectl_bin, plan.kubeconfig, plan.kube_context, "apply", "-f", "-"),
            input_text=export_json,
            timeout=30,
        )
        exported = wait_for_image_export(plan)
        status = exported.get("status") or {}
        print(
            f"  Exported {green(f'{plan.image_namespace}/{plan.output_image_name}')} "
            f"(size: {format_bytes(int(status.get('size') or 0))}, "
            f"storageClass: {status.get('storageClassName') or '-'})",
            flush=True,
        )
    finally:
        signal.signal(signal.SIGINT, prev_int)
        signal.signal(signal.SIGTERM, prev_term)
        if interrupted:
            print(yellow("\nInterrupted — cleaning up temporary builder resources..."), flush=True)
        step_header(4, total_steps, "Cleaning up temporary builder VM and PVC")
        cleanup_builder_resources(plan, delete_secret=bool(user_data and use_secret))

    if plan.update_devsy_contexts:
        step_header(5, total_steps, "Updating Devsy Harvester provider image selection")
        original_default = next((c.name for c in plan.update_devsy_contexts if c.is_default), "")
        if not original_default:
            original_default = next(
                (c.name for c in discover_devsy_harvester_contexts() if c.is_default),
                "",
            )
        update_devsy_contexts(plan, original_default_context=original_default)

    elapsed = int(time.monotonic() - started)
    banner(f"Done in {elapsed}s — Harvester image {plan.image_namespace}/{plan.output_image_name} is ready")


def print_plan_summary(plan: BakePlan) -> None:
    banner("Harvester Image Bake Plan")
    rows = [
        ("Kubeconfig", plan.kubeconfig or "(default)"),
        ("Kubectl Context", plan.kube_context or "(current)"),
        ("Base Image", f"{plan.base_image.display_name} ({plan.base_image.ref}, {format_bytes(plan.base_image.size_bytes)})"),
        ("Output Image", f"{plan.image_namespace}/{plan.output_image_name}"),
        ("Cloud-Init Template", plan.cloud_init_template or ("(SSH public key)" if plan.ssh_public_key else "(none)")),
        ("VM Network", plan.network or "(cluster pod network)"),
        ("Builder Spec", f"{plan.builder_vm_name} ({plan.cpu} vCPU, {plan.memory} RAM, {plan.disk} disk in ns/{plan.vm_namespace})"),
        ("Export StorageClass", plan.output_storage_class),
        ("SSH Target", f"{plan.ssh_user}@<guest-ip>:{plan.ssh_port}"),
        (
            "Update Devsy",
            ", ".join(c.name for c in plan.update_devsy_contexts) if plan.update_devsy_contexts else "no",
        ),
    ]
    width = max(len(k) for k, _ in rows)
    for key, value in rows:
        print(f"  {bold(key.ljust(width))} : {value}")
    print()


def choose_target(
    args: argparse.Namespace,
    devsy_contexts: list[DevsyHarvesterContext],
    kubectl_bin: str,
) -> tuple[str, str, DevsyHarvesterContext | None]:
    if args.devsy_context:
        match = next((c for c in devsy_contexts if c.name == args.devsy_context), None)
        if not match:
            available = ", ".join(c.name for c in devsy_contexts) or "none"
            raise RuntimeError(f"Devsy context '{args.devsy_context}' with Harvester provider not found (available: {available}).")
        return args.kubeconfig or match.kubeconfig, args.kube_context or match.kube_context, match

    if args.kubeconfig or args.kube_context:
        return args.kubeconfig or "", args.kube_context or "", None

    targets: list[KubeTarget] = [
        KubeTarget(
            kubeconfig=c.kubeconfig,
            context=c.kube_context,
            label=(
                f"Devsy context '{c.name}'"
                f"{' (default)' if c.is_default else ''} — "
                f"cluster '{c.kube_context or 'current'}' "
                f"({Path(c.kubeconfig).name if c.kubeconfig else 'default kubeconfig'})"
            ),
            devsy_context=c,
        )
        for c in devsy_contexts
    ]

    kube_targets = discover_kubectl_contexts(kubectl_bin)
    if not targets:
        targets = kube_targets
    elif kube_targets:
        targets.append(KubeTarget(kubeconfig="", context="", label="Choose a different kubeconfig / kubectl context..."))

    if not targets:
        raise RuntimeError(
            "No Devsy Harvester contexts or local kubeconfig contexts were found. "
            "Pass --kubeconfig / --kube-context or configure KUBECONFIG."
        )

    if args.yes:
        chosen = targets[0]
        return chosen.kubeconfig, chosen.context, chosen.devsy_context

    print(bold("\nSelect Harvester connection:"))
    picked_idx = prompt_choice("Connection", [t.label for t in targets], default_index=0)
    picked = targets[picked_idx]
    if picked.devsy_context is None and not picked.kubeconfig and not picked.context:
        print(bold("\nAvailable kubectl contexts:"))
        k_idx = prompt_choice("kubectl context", [t.label for t in kube_targets], default_index=0)
        picked = kube_targets[k_idx]
    return picked.kubeconfig, picked.context, picked.devsy_context


def choose_base_image(
    args: argparse.Namespace,
    images: list[HarvesterImage],
    current_image: str,
) -> HarvesterImage:
    usable = [img for img in images if img.imported and not img.is_iso and img.storage_class]
    if not usable:
        raise RuntimeError(
            "No ready non-ISO Harvester images found in this namespace. "
            "Try passing --image-namespace '*' to search all namespaces."
        )

    if args.base_image:
        needle = args.base_image.strip()
        match = next(
            (img for img in usable if needle in (img.ref, img.name, img.display_name)),
            None,
        )
        if not match:
            names = ", ".join(f"{i.display_name} ({i.ref})" for i in usable)
            raise RuntimeError(f"Base image '{needle}' not found among ready images: {names}")
        return match

    default_idx = 0
    for idx, img in enumerate(usable):
        if current_image and current_image in (img.ref, img.name):
            default_idx = idx
            break

    if args.yes:
        return usable[default_idx]

    print(bold("\nAvailable Harvester images:"))
    name_w = max(len(img.display_name) for img in usable)
    ref_w = max(len(img.ref) for img in usable)
    os_w = max(len(img.os_type) for img in usable)
    labels = []
    for img in usable:
        tag = f"  {green('(current Devsy image)')}" if current_image and current_image in (img.ref, img.name) else ""
        labels.append(
            f"{bold(img.display_name.ljust(name_w))}  {dim(img.ref.ljust(ref_w))}  "
            f"os={img.os_type.ljust(os_w)}  size={format_bytes(img.size_bytes):<10}  age={img.age}{tag}"
        )
    skipped_isos = [img.display_name for img in images if img.is_iso]
    if skipped_isos:
        print(dim(f"  (Skipping ISO images: {', '.join(skipped_isos)})"))
    picked_idx = prompt_choice("Base image to pre-bake from", labels, default_index=default_idx)
    return usable[picked_idx]


def build_plan_interactive(args: argparse.Namespace) -> BakePlan:
    banner("Harvester Pre-Baked VM Image Builder")

    devsy_contexts = discover_devsy_harvester_contexts()
    kubectl_bin = args.kubectl_path or shutil.which("kubectl")
    if not kubectl_bin:
        for ctx in devsy_contexts:
            if ctx.kubectl_path and Path(ctx.kubectl_path).is_file():
                kubectl_bin = ctx.kubectl_path
                break
    if not kubectl_bin:
        raise RuntimeError("kubectl not found in PATH. Install kubectl or pass --kubectl-path.")

    kubeconfig, kube_context, devsy_ctx = choose_target(args, devsy_contexts, kubectl_bin)
    if devsy_ctx and devsy_ctx.kubectl_path and not args.kubectl_path:
        kubectl_bin = devsy_ctx.kubectl_path

    print(dim(f"\nChecking Harvester cluster ({kube_context or 'current'})..."))
    verify_harvester_cluster(kubectl_bin, kubeconfig, kube_context)

    vm_namespace = args.vm_namespace or (devsy_ctx.vm_namespace if devsy_ctx else "default")
    image_namespace = args.image_namespace or (devsy_ctx.image_namespace if devsy_ctx else "default")

    images = list_harvester_images(kubectl_bin, kubeconfig, kube_context, image_namespace)
    if not images and image_namespace != "*" and not args.image_namespace:
        images = list_harvester_images(kubectl_bin, kubeconfig, kube_context, "*")
        if images:
            image_namespace = images[0].namespace

    base_image = choose_base_image(args, images, devsy_ctx.current_image if devsy_ctx else "")
    image_namespace = base_image.namespace if image_namespace == "*" else image_namespace

    existing_names = {img.name for img in images if img.namespace == image_namespace}
    suggested_name = suggest_output_name(base_image, existing_names)
    if args.output_image:
        output_name = args.output_image.strip()
        if not DNS1123_RE.match(output_name):
            raise RuntimeError(f"Output image name '{output_name}' must be a valid DNS-1123 label (lowercase letters, digits, '-').")
        if output_name in existing_names:
            raise RuntimeError(f"Harvester image '{image_namespace}/{output_name}' already exists; choose a different name.")
    elif args.yes:
        output_name = suggested_name
    else:
        while True:
            output_name = prompt_text("\nNew Harvester image name", suggested_name)
            if not DNS1123_RE.match(output_name):
                sanitized = sanitize_dns1123(output_name)
                print(yellow(f"  Invalid Kubernetes name. Use lowercase letters, numbers, and '-' (e.g. '{sanitized}')."))
                continue
            if output_name in existing_names:
                print(yellow(f"  Image '{image_namespace}/{output_name}' already exists. Pick a new name to avoid breaking existing PVCs."))
                continue
            break

    # Cloud-init template selection
    cloud_init_template = args.cloud_init_template
    if cloud_init_template is None:
        templates = list_cloud_init_templates(kubectl_bin, kubeconfig, kube_context, vm_namespace)
        default_tpl = devsy_ctx.cloud_init_template if devsy_ctx else ""
        if default_tpl and default_tpl not in templates:
            templates.insert(0, default_tpl)
        if args.yes:
            cloud_init_template = default_tpl or (templates[0] if templates else "")
        elif templates:
            choices = [*templates, "(none — base image already configured for SSH)"]
            def_idx = templates.index(default_tpl) if default_tpl in templates else 0
            print(bold("\nHarvester cloud-init templates:"))
            picked = prompt_choice("Cloud-init template for baking", choices, default_index=def_idx)
            cloud_init_template = "" if picked == len(templates) else templates[picked]
        else:
            cloud_init_template = ""

    # Network selection
    network = args.network
    if network is None:
        networks = list_vm_networks(kubectl_bin, kubeconfig, kube_context, vm_namespace)
        default_net = devsy_ctx.network if devsy_ctx else (networks[0] if networks else "")
        if default_net and default_net not in networks:
            networks.insert(0, default_net)
        if args.yes or (devsy_ctx and devsy_ctx.network):
            network = default_net
        elif networks:
            choices = [*networks, "(cluster pod network)"]
            def_idx = networks.index(default_net) if default_net in networks else 0
            print(bold("\nHarvester VM networks:"))
            picked = prompt_choice("VM network for builder", choices, default_index=def_idx)
            network = "" if picked == len(networks) else networks[picked]
        else:
            network = ""

    # Disk size (must exceed base image virtualSize)
    min_gib = min_disk_gib(base_image)
    default_disk = f"{min_gib}Gi"
    if args.disk:
        disk = args.disk.strip()
        disk_bytes = parse_quantity_bytes(disk)
        if not disk_bytes or disk_bytes < base_image.virtual_size_bytes:
            raise RuntimeError(
                f"Disk size '{disk}' is invalid or smaller than base image virtual size ({format_bytes(base_image.virtual_size_bytes)})."
            )
    elif args.yes:
        disk = default_disk
    else:
        while True:
            disk = prompt_text(f"\nBuilder root disk size (min {min_gib}Gi; Devsy auto-expands larger disks on boot)", default_disk)
            disk_bytes = parse_quantity_bytes(disk)
            if not disk_bytes:
                print(yellow("  Enter a Kubernetes storage quantity like 10Gi or 20Gi."))
                continue
            if disk_bytes < base_image.virtual_size_bytes:
                print(yellow(f"  Must be at least {min_gib}Gi for this base image."))
                continue
            break

    # Storage class for exported image
    output_sc = (
        args.storage_class
        or base_image.target_storage_class
        or (devsy_ctx.storage_class if devsy_ctx else "")
        or discover_default_storage_class(kubectl_bin, kubeconfig, kube_context)
    )

    # SSH config
    ssh_user = args.ssh_user or (devsy_ctx.ssh_user if devsy_ctx else "")
    if not ssh_user:
        ssh_user = "ubuntu" if args.yes else prompt_text("\nSSH username inside the builder VM", "ubuntu")
    ssh_port = str(args.ssh_port or (devsy_ctx.ssh_port if devsy_ctx else "22"))
    ssh_flags_raw = args.ssh_flags if args.ssh_flags is not None else (devsy_ctx.ssh_flags if devsy_ctx else "")
    ssh_flags = shlex.split(ssh_flags_raw) if ssh_flags_raw else []
    ssh_public_key = devsy_ctx.ssh_public_key if devsy_ctx else ""

    # Decide which Devsy contexts to update
    same_cluster_contexts = [
        c for c in devsy_contexts
        if c.kubeconfig == kubeconfig and c.kube_context == kube_context and c.image_namespace == image_namespace
    ]
    update_contexts: list[DevsyHarvesterContext] = []
    if args.no_update_devsy:
        update_contexts = []
    elif args.update_devsy:
        by_name = {c.name: c for c in devsy_contexts}
        for name in args.update_devsy:
            if name not in by_name:
                raise RuntimeError(f"Unknown Devsy context for --update-devsy: {name}")
            update_contexts.append(by_name[name])
    elif same_cluster_contexts:
        if args.yes:
            update_contexts = [devsy_ctx] if devsy_ctx else same_cluster_contexts[:1]
        elif len(same_cluster_contexts) == 1:
            if prompt_yes_no(f"\nPoint Devsy context '{same_cluster_contexts[0].name}' at '{image_namespace}/{output_name}' when done?", default=True):
                update_contexts = same_cluster_contexts
        else:
            all_names = ", ".join(c.name for c in same_cluster_contexts)
            options = [
                f"Update all matching Devsy contexts ({all_names})",
                *[f"Update only '{c.name}'" for c in same_cluster_contexts],
                "Do not update Devsy (just create the Harvester image)",
            ]
            print(bold("\nUpdate Devsy Harvester image after baking?"))
            picked = prompt_choice("Devsy update", options, default_index=0)
            if picked == 0:
                update_contexts = same_cluster_contexts
            elif picked <= len(same_cluster_contexts):
                update_contexts = [same_cluster_contexts[picked - 1]]

    return BakePlan(
        kubectl_bin=kubectl_bin,
        kubeconfig=kubeconfig,
        kube_context=kube_context,
        vm_namespace=vm_namespace,
        image_namespace=image_namespace,
        base_image=base_image,
        output_image_name=output_name,
        output_storage_class=output_sc,
        output_storage_params=base_image.storage_class_params,
        cloud_init_template=cloud_init_template,
        network=network,
        cpu=args.cpu,
        memory=args.memory,
        disk=disk,
        ssh_user=ssh_user,
        ssh_port=ssh_port,
        ssh_flags=ssh_flags,
        ssh_public_key=ssh_public_key,
        builder_vm_name=f"devsy-bake-{secrets.token_hex(3)}",
        update_devsy_contexts=update_contexts,
        ready_timeout_seconds=args.ready_timeout,
        export_timeout_seconds=args.export_timeout,
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Dynamically bake a reusable Harvester VM image from any available Harvester image."
    )
    parser.add_argument("--devsy-context", help="Devsy context to inherit Harvester settings from.")
    parser.add_argument("--kubeconfig", help="Path to Harvester kubeconfig file.")
    parser.add_argument("--kube-context", help="kubectl context name for Harvester.")
    parser.add_argument("--kubectl-path", help="Explicit path to kubectl binary.")
    parser.add_argument("--vm-namespace", help="Namespace for the temporary builder VM.")
    parser.add_argument("--image-namespace", help="Namespace for Harvester VirtualMachineImages (use '*' for all).")
    parser.add_argument("--base-image", help="Base image display name, name, or namespace/name.")
    parser.add_argument("--output-image", help="Name for the exported Harvester VirtualMachineImage.")
    parser.add_argument("--cloud-init-template", help="Harvester cloud-init ConfigMap (namespace/name or '' for none).")
    parser.add_argument("--network", help="Harvester VM network attachment (namespace/name or '' for pod network).")
    parser.add_argument("--storage-class", help="Target storage class for the exported Harvester image.")
    parser.add_argument("--cpu", type=int, default=4, help="Builder VM vCPU cores (default: 4).")
    parser.add_argument("--memory", default="8Gi", help="Builder VM memory (default: 8Gi).")
    parser.add_argument("--disk", help="Builder VM root disk size (e.g. 10Gi).")
    parser.add_argument("--ssh-user", help="SSH username inside the builder VM.")
    parser.add_argument("--ssh-port", help="SSH port inside the builder VM.")
    parser.add_argument("--ssh-flags", help="Extra SSH flags (e.g. '-i ~/.ssh/id_ed25519').")
    parser.add_argument("--update-devsy", action="append", help="Devsy context(s) to point at the new image (repeatable).")
    parser.add_argument("--no-update-devsy", action="store_true", help="Do not update any Devsy provider settings.")
    parser.add_argument("--ready-timeout", type=int, default=900, help="Seconds to wait for builder VM boot/cloud-init (default: 900).")
    parser.add_argument("--export-timeout", type=int, default=600, help="Seconds to wait for Harvester image export (default: 600).")
    parser.add_argument("--dry-run", action="store_true", help="Discover cluster resources and print the bake plan without creating anything.")
    parser.add_argument("-y", "--yes", action="store_true", help="Accept defaults non-interactively without confirmation prompts.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    plan = build_plan_interactive(args)
    print_plan_summary(plan)
    if args.dry_run:
        print(yellow("Dry-run mode: no Harvester or Devsy resources were modified."))
        return 0
    if not args.yes and not prompt_yes_no("Proceed with baking this Harvester image?", default=True):
        print("Cancelled.")
        return 0
    execute_bake(plan)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print(yellow("\nCancelled by user."), file=sys.stderr)
        sys.exit(130)
    except Exception as error:
        print(red(f"\nError: {error}"), file=sys.stderr)
        sys.exit(1)
