"""Advance the marketplace and pstack pins using the devcontainer's checkout validation."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import ModuleType
from typing import Callable

from maintenance_robot.common import SHA, MaintenanceError, PhaseResult, Runner, load_allowlist, repo_relative

SETUP_SCRIPT = Path(".devcontainer/scripts/ensure-agent-workflows.py")
ALLOWLIST = "plugins_pin.json"
PSTACK_ALLOWLIST = "pstack_pin.json"


def load_setup_module(repo_root: Path) -> ModuleType:
    """Load the devcontainer setup script that owns the upstream URL and validation."""
    spec = importlib.util.spec_from_file_location("ensure_agent_workflows", repo_root / SETUP_SCRIPT)
    if spec is None or spec.loader is None:
        raise MaintenanceError(f"could not load {SETUP_SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def resolve_latest(upstream: str, ref: str, runner: Runner = subprocess.run) -> str:
    try:
        result = runner(
            ["git", "ls-remote", "--exit-code", upstream, f"refs/heads/{ref}"],
            capture_output=True, text=True, check=False, timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise MaintenanceError(f"could not query {upstream}") from exc
    if result.returncode != 0:
        raise MaintenanceError(f"git ls-remote could not resolve {ref} on {upstream} (status {result.returncode})")
    rows = [line.split() for line in result.stdout.splitlines() if line.strip()]
    if len(rows) != 1 or len(rows[0]) != 2 or not SHA.fullmatch(rows[0][0]):
        raise MaintenanceError(f"git ls-remote returned an unexpected answer for {ref}")
    return rows[0][0]


def validate_revision(setup: ModuleType, revision: str, cache_root: Path) -> str:
    """Fetch, validate, and stage the complete Luna Factory bundle exactly as the devcontainer would.

    Returns the RCC plugin version published at that revision.
    """
    try:
        checkout = setup.ensure_checkout(revision, cache_root)
        setup.staged_luna_files(checkout)
        manifest = json.loads((checkout.path / setup.PLUGIN_RELATIVE_PATH / "plugin.json").read_text(encoding="utf-8"))
    except (setup.SetupError, OSError, json.JSONDecodeError) as exc:
        raise MaintenanceError(f"{revision} failed devcontainer validation: {exc}") from exc
    return str(manifest.get("version", "unknown"))


def read_pin(lockfile: Path) -> str:
    current = lockfile.read_text(encoding="utf-8").strip()
    if not SHA.fullmatch(current):
        raise MaintenanceError(f"{lockfile.name} does not contain a full commit SHA")
    return current


def update(
    repo_root: Path,
    allowlists: Path,
    *,
    setup: ModuleType | None = None,
    resolve: Callable[[str, str], str] = resolve_latest,
    validate: Callable[[ModuleType, str, Path], str] = validate_revision,
) -> PhaseResult:
    result = PhaseResult("plugins_pin", "joshyorko/plugins pin")
    config = load_allowlist(allowlists / ALLOWLIST, {"ref", "lockfile", "references"})
    lock_relative = repo_relative(config["lockfile"], "lockfile")
    references = [repo_relative(item, "references") for item in config["references"]]
    setup = setup or load_setup_module(repo_root)
    lockfile = repo_root / lock_relative
    current = read_pin(lockfile)
    latest = resolve(setup.UPSTREAM, config["ref"])
    if latest == current:
        result.notes.append(f"already at the latest `{config['ref']}` ({current[:12]})")
        return result

    with tempfile.TemporaryDirectory(prefix="work-jatt-plugins-pin-") as temporary:
        cache_root = Path(temporary)
        latest_version = validate(setup, latest, cache_root)
        try:
            current_version = validate(setup, current, cache_root)
        except MaintenanceError as exc:
            current_version = "unknown"
            result.warnings.append(f"could not read the current pin's RCC plugin version: {exc}")

    lockfile.write_text(f"{latest}\n", encoding="utf-8")
    result.touched(lock_relative)
    for relative in references:
        path = repo_root / relative
        text = path.read_text(encoding="utf-8")
        if current not in text:
            result.warnings.append(f"{relative} does not mention the current pin; left unchanged")
            continue
        path.write_text(text.replace(current, latest), encoding="utf-8")
        result.touched(relative)
    base = setup.UPSTREAM.removesuffix(".git")
    result.change(f"commit (RCC plugin {current_version} → {latest_version})", current[:12], latest[:12],
                  f"{base}/compare/{current}...{latest}")
    result.notes.append("the new commit passed the devcontainer's checkout validation and Luna Factory staging with V3 and legacy definitions")
    return result


def update_pstack(
    repo_root: Path,
    allowlists: Path,
    *,
    setup: ModuleType | None = None,
    resolve: Callable[[str, str], str] = resolve_latest,
) -> PhaseResult:
    result = PhaseResult("pstack_pin", "backnotprop/pstack pin")
    config = load_allowlist(allowlists / PSTACK_ALLOWLIST, {"ref", "lockfile"})
    relative = repo_relative(config["lockfile"], "lockfile")
    lockfile = repo_root / relative
    current = read_pin(lockfile)
    setup = setup or load_setup_module(repo_root)
    upstream = setup.PSTACK_UPSTREAM
    latest = resolve(upstream, config["ref"])
    if latest == current:
        result.notes.append(f"already at the latest `{config['ref']}` ({current[:12]})")
        return result

    with tempfile.TemporaryDirectory(prefix="work-jatt-pstack-pin-") as temporary:
        try:
            setup.ensure_checkout(latest, Path(temporary), upstream)
        except setup.SetupError as exc:
            raise MaintenanceError(f"{latest} failed devcontainer validation: {exc}") from exc

    lockfile.write_text(f"{latest}\n", encoding="utf-8")
    result.touched(relative)
    result.change("commit", current[:12], latest[:12], f"{upstream.removesuffix('.git')}/compare/{current}...{latest}")
    result.notes.append("The devcontainer validated the pstack manifest and required skill files.")
    return result
