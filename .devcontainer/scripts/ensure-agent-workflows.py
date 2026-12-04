#!/usr/bin/env python3
"""Install the pinned RCC plugin and Luna Factory V2 files for this user."""

from __future__ import annotations

from dataclasses import dataclass
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
UPSTREAM = "https://github.com/joshyorko/plugins.git"
MARKETPLACE = "plugins"
PLUGIN_ID = "rcc@plugins"
PLUGIN_RELATIVE_PATH = Path("plugins/rcc")
V2_INSTALLER = Path("plugins/luna-factory-t3/install.sh")
V2_FILES = (
    Path("luna-factory-v2.ts"),
    Path("v2/convergence.ts"),
    Path("v2/proof.ts"),
)
SKILL_FILES = (
    Path("rcc-core/SKILL.md"),
    Path("action-server/SKILL.md"),
)
REPAIR = "bash .devcontainer/scripts/setup-provider-plugins.sh"


class SetupError(RuntimeError):
    pass


@dataclass(frozen=True)
class ComponentResult:
    name: str
    state: str
    detail: str
    repair: str = REPAIR


@dataclass(frozen=True)
class PinnedCheckout:
    revision: str
    path: Path


def home_path() -> Path:
    return Path(os.environ.get("HOME", str(Path.home()))).expanduser().resolve()


def run(
    args: list[str],
    *,
    env: dict[str, str] | None = None,
    timeout: int = 60,
    allow_failure: bool = False,
) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(
            args,
            env=env,
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired) as exc:
        raise SetupError(f"{Path(args[0]).name} could not run") from exc
    if result.returncode and not allow_failure:
        raise SetupError(f"{Path(args[0]).name} exited with status {result.returncode}")
    return result


def load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError) as exc:
        raise SetupError(f"could not read {path.name}") from exc


def save_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    staged = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        staged.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
        os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)


def read_revision() -> str:
    revision = (ROOT / ".devcontainer/plugins.lock").read_text(encoding="utf-8").strip()
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise SetupError(".devcontainer/plugins.lock must contain one full lowercase commit SHA")
    return revision


def checked_git(path: Path, *args: str) -> str:
    result = run(["git", "-C", str(path), *args])
    return result.stdout.strip()


def validate_checkout(path: Path, revision: str) -> None:
    if path.is_symlink() or not path.is_dir():
        raise SetupError("pinned checkout path is not a managed directory")
    if checked_git(path, "config", "--get", "remote.origin.url") != UPSTREAM:
        raise SetupError("pinned checkout has a different origin")
    if checked_git(path, "rev-parse", "HEAD") != revision:
        raise SetupError("pinned checkout has a different revision")
    if checked_git(path, "status", "--porcelain", "--untracked-files=all"):
        raise SetupError("pinned checkout has local changes")

    codex_catalog = load_json(path / ".agents/plugins/marketplace.json")
    claude_catalog = load_json(path / ".claude-plugin/marketplace.json")
    rcc_manifest = load_json(path / PLUGIN_RELATIVE_PATH / "plugin.json")
    if codex_catalog.get("name") != MARKETPLACE or claude_catalog.get("name") != MARKETPLACE:
        raise SetupError("pinned checkout does not contain both expected marketplaces")
    if not any(plugin.get("name") == "rcc" for plugin in codex_catalog.get("plugins", [])):
        raise SetupError("pinned Codex marketplace does not contain RCC")
    if not any(plugin.get("name") == "rcc" for plugin in claude_catalog.get("plugins", [])):
        raise SetupError("pinned Claude marketplace does not contain RCC")
    if rcc_manifest.get("name") != "rcc":
        raise SetupError("pinned RCC package metadata is missing")
    if any(not (path / PLUGIN_RELATIVE_PATH / "skills" / skill).is_file() for skill in SKILL_FILES):
        raise SetupError("pinned RCC package is missing a required skill")
    if not (path / V2_INSTALLER).is_file():
        raise SetupError("pinned Luna Factory installer is missing")
    if any(not (path / "plugins/luna-factory-t3/workflows" / workflow).is_file() for workflow in V2_FILES):
        raise SetupError("pinned Luna Factory V2 workflow files are incomplete")


def ensure_checkout(revision: str, cache_root: Path) -> PinnedCheckout:
    cache_root.mkdir(parents=True, exist_ok=True)
    checkout = cache_root / revision
    if checkout.exists() or checkout.is_symlink():
        validate_checkout(checkout, revision)
        return PinnedCheckout(revision, checkout)

    staged = Path(tempfile.mkdtemp(prefix=f".plugins-{revision}.", dir=cache_root))
    try:
        run(["git", "-C", str(staged), "init", "--quiet"])
        run(["git", "-C", str(staged), "remote", "add", "origin", UPSTREAM])
        run(["git", "-C", str(staged), "fetch", "--depth=1", "origin", revision])
        run(["git", "-C", str(staged), "checkout", "--quiet", "--detach", "FETCH_HEAD"])
        validate_checkout(staged, revision)
        try:
            os.rename(staged, checkout)
        except FileExistsError:
            validate_checkout(checkout, revision)
        return PinnedCheckout(revision, checkout)
    finally:
        if staged.exists():
            shutil.rmtree(staged, ignore_errors=True)


def canonical_path(value: str | Path) -> Path:
    return Path(value).expanduser().resolve()


def parse_json_output(result: subprocess.CompletedProcess[str], label: str) -> dict[str, Any]:
    try:
        value = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise SetupError(f"{label} returned invalid JSON") from exc
    if not isinstance(value, dict):
        raise SetupError(f"{label} returned an unexpected response")
    return value


def codex_state(home: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    marketplaces = parse_json_output(
        run(["codex", "plugin", "marketplace", "list", "--json"]),
        "Codex marketplace list",
    )
    plugins = parse_json_output(
        run(["codex", "plugin", "list", "--json"]),
        "Codex plugin list",
    )
    if not isinstance(marketplaces.get("marketplaces"), list):
        raise SetupError("Codex marketplace list has no marketplace array")
    if not isinstance(plugins.get("installed"), list):
        raise SetupError("Codex plugin list has no installed array")
    return marketplaces, plugins


def codex_marketplace_entry(marketplaces: dict[str, Any]) -> dict[str, Any] | None:
    matches = [item for item in marketplaces["marketplaces"] if item.get("name") == MARKETPLACE]
    if len(matches) > 1:
        raise SetupError("Codex has multiple marketplaces named plugins")
    return matches[0] if matches else None


def codex_package_path(plugin: dict[str, Any]) -> Path | None:
    source = plugin.get("source", {})
    if not isinstance(source, dict):
        return None
    path = source.get("path") if isinstance(source, dict) else None
    if source.get("source") != "local" or not isinstance(path, str):
        return None
    return canonical_path(path)


def verify_codex_skills(plugin: dict[str, Any], home: Path) -> None:
    version = str(plugin.get("version", ""))
    if not re.fullmatch(r"[0-9A-Za-z._-]+", version):
        raise SetupError("Codex RCC plugin version is missing")
    codex_home = canonical_path(os.environ.get("CODEX_HOME", home / ".codex"))
    skills = codex_home / "plugins/cache/plugins/rcc" / version / "skills"
    if any(not (skills / skill).is_file() for skill in SKILL_FILES):
        raise SetupError("Codex RCC is enabled but required cached skills are missing")


def ensure_codex(checkout: PinnedCheckout, state: dict[str, Any]) -> ComponentResult:
    if not shutil.which("codex"):
        return ComponentResult("Codex", "SKIPPED", "codex CLI is not installed")
    try:
        version = run(["codex", "--version"]).stdout.strip()
        codex_home = home_path()
        marketplaces, plugins = codex_state(codex_home)
        matching_names = [
            item for item in plugins["installed"]
            if item.get("name") == "rcc" and item.get("pluginId") != PLUGIN_ID
        ]
        if matching_names:
            raise SetupError("Codex already has RCC installed from another marketplace")
        installed = [item for item in plugins["installed"] if item.get("pluginId") == PLUGIN_ID]
        if len(installed) > 1:
            raise SetupError("Codex has duplicate rcc@plugins installations")
        plugin = installed[0] if installed else None
        if plugin and not plugin.get("enabled", False):
            return ComponentResult("Codex", "SKIPPED", f"{version}; rcc@plugins is explicitly disabled")
        if plugin and codex_package_path(plugin) != checkout.path / PLUGIN_RELATIVE_PATH:
            old_root = state.get("pluginRoot", state.get("marketplaceRoot"))
            if not state.get("pluginOwned") or codex_package_path(plugin) != canonical_path(old_root or "") / PLUGIN_RELATIVE_PATH:
                raise SetupError("Codex rcc@plugins points to an unmanaged package source")

        existing = codex_marketplace_entry(marketplaces)
        if (
            plugin
            and codex_package_path(plugin) != checkout.path / PLUGIN_RELATIVE_PATH
            and existing
            and canonical_path(existing.get("root", "")) == checkout.path
        ):
            run(["codex", "plugin", "remove", PLUGIN_ID])
            state["pluginOwned"] = False
            plugin = None
            installed = []
        if existing and canonical_path(existing.get("root", "")) != checkout.path:
            old_root = state.get("marketplaceRoot")
            if not state.get("marketplaceOwned") or existing.get("root") != old_root:
                raise SetupError("Codex marketplace plugins points to an unmanaged source")
            dependents = [
                item for item in plugins["installed"]
                if item.get("marketplaceName") == MARKETPLACE
            ]
            unmanaged = [item for item in dependents if item.get("pluginId") != PLUGIN_ID]
            if unmanaged or (plugin and not state.get("pluginOwned")):
                raise SetupError("Codex marketplace plugins has unmanaged installed plugins")
            if plugin:
                run(["codex", "plugin", "remove", PLUGIN_ID])
                state["pluginOwned"] = False
                plugin = None
                installed = []
            run(["codex", "plugin", "marketplace", "remove", MARKETPLACE])
            state["marketplaceOwned"] = False
            existing = None

        if not existing:
            run(["codex", "plugin", "marketplace", "add", str(checkout.path), "--json"])
            state["marketplaceOwned"] = True
            state["marketplaceRoot"] = str(checkout.path)
            marketplaces, _ = codex_state(codex_home)
            existing = codex_marketplace_entry(marketplaces)
            if existing is None or canonical_path(existing.get("root", "")) != checkout.path:
                raise SetupError("Codex did not register the pinned plugins marketplace")
        else:
            state.setdefault("marketplaceOwned", False)
            state["marketplaceRoot"] = str(checkout.path)

        if installed:
            if codex_package_path(plugin) != checkout.path / PLUGIN_RELATIVE_PATH:
                raise SetupError("Codex rcc@plugins points to an unmanaged package source")
        else:
            run(["codex", "plugin", "add", PLUGIN_ID, "--json"])
            state["pluginOwned"] = True
            state["marketplaceOwned"] = state.get("marketplaceOwned", False)
            marketplaces, plugins = codex_state(codex_home)
            installed = [item for item in plugins["installed"] if item.get("pluginId") == PLUGIN_ID]
            if len(installed) != 1 or not installed[0].get("enabled", False):
                raise SetupError("Codex did not enable rcc@plugins")
            plugin = installed[0]
            state["pluginRoot"] = str(checkout.path)
        verify_codex_skills(plugin, codex_home)
        state["marketplaceRoot"] = str(checkout.path)
        state.setdefault("pluginRoot", str(checkout.path))
        return ComponentResult("Codex", "READY", f"{version}; plugins marketplace registered and RCC skills are enabled")
    except (SetupError, OSError, TypeError, ValueError) as exc:
        return ComponentResult("Codex", "BLOCKED", str(exc))


def settings_path(home: Path) -> Path:
    configured = os.environ.get("CLAUDE_CONFIG_DIR")
    return canonical_path(configured) / "settings.json" if configured else home / ".claude/settings.json"


def claude_marketplace_sources(home: Path) -> list[dict[str, Any]]:
    settings = load_json(settings_path(home))
    if not isinstance(settings, dict):
        raise SetupError("Claude user settings are not a JSON object")
    known = load_json(settings_path(home).parent / "plugins/known_marketplaces.json")
    if not isinstance(known, dict):
        raise SetupError("Claude marketplace state is not a JSON object")
    sources: list[dict[str, Any]] = []
    configured = settings.get("extraKnownMarketplaces", {})
    if configured and not isinstance(configured, dict):
        raise SetupError("Claude extraKnownMarketplaces has an unexpected shape")
    if isinstance(configured, dict) and MARKETPLACE in configured:
        sources.append(configured[MARKETPLACE])
    if MARKETPLACE in known:
        sources.append(known[MARKETPLACE])
    return sources


def claude_source_path(entry: dict[str, Any]) -> Path | None:
    source = entry.get("source", entry)
    if isinstance(source, str):
        return canonical_path(source)
    if not isinstance(source, dict):
        return None
    source_type = source.get("source")
    path = source.get("path")
    if source_type in {"directory", "local"} and isinstance(path, str):
        return canonical_path(path)
    return None


def claude_plugin_enabled(home: Path) -> bool | None:
    settings = load_json(settings_path(home))
    if not isinstance(settings, dict):
        raise SetupError("Claude user settings are not a JSON object")
    enabled = settings.get("enabledPlugins", {})
    if enabled and not isinstance(enabled, dict):
        raise SetupError("Claude enabledPlugins has an unexpected shape")
    value = enabled.get(PLUGIN_ID) if isinstance(enabled, dict) else None
    return value if isinstance(value, bool) else None


def claude_skills_present(home: Path, version: str) -> bool:
    config_dir = canonical_path(os.environ.get("CLAUDE_CONFIG_DIR", home / ".claude"))
    skills = config_dir / "plugins/cache/plugins/rcc" / version / "skills"
    return all((skills / skill).is_file() for skill in SKILL_FILES)


def claude_help_supports_user_scope() -> bool:
    marketplace_help = run(
        ["claude", "plugin", "marketplace", "add", "--help"],
        allow_failure=True,
    )
    install_help = run(
        ["claude", "plugin", "install", "--help"],
        allow_failure=True,
    )
    return (
        marketplace_help.returncode == 0
        and install_help.returncode == 0
        and "--scope" in marketplace_help.stdout
        and "--scope" in install_help.stdout
        and "user" in marketplace_help.stdout.lower()
        and "user" in install_help.stdout.lower()
    )


def ensure_claude(checkout: PinnedCheckout, state: dict[str, Any]) -> ComponentResult:
    if not shutil.which("claude"):
        return ComponentResult("Claude Code", "SKIPPED", "claude CLI is not installed")
    try:
        version = run(["claude", "--version"]).stdout.strip()
        if not claude_help_supports_user_scope():
            raise SetupError("installed Claude CLI does not document unattended user-scope plugin commands")
        home = home_path()
        enabled = claude_plugin_enabled(home)
        if enabled is False:
            return ComponentResult("Claude Code", "SKIPPED", f"{version}; rcc@plugins is explicitly disabled")
        settings = load_json(settings_path(home))
        enabled_plugins = settings.get("enabledPlugins", {})
        if not isinstance(enabled_plugins, dict):
            raise SetupError("Claude enabledPlugins has an unexpected shape")
        other_rcc = [
            plugin_id for plugin_id, value in enabled_plugins.items()
            if value and plugin_id.startswith("rcc@") and plugin_id != PLUGIN_ID
        ]
        if other_rcc:
            raise SetupError("Claude already has RCC enabled from another marketplace")
        current_sources = claude_marketplace_sources(home)
        source_paths = [claude_source_path(item) for item in current_sources]
        if any(path is None for path in source_paths):
            raise SetupError("Claude marketplace plugins has an unknown source")
        if source_paths and any(path != checkout.path for path in source_paths):
            old_path = state.get("marketplaceRoot")
            if not state.get("marketplaceOwned") or any(str(path) != old_path for path in source_paths):
                raise SetupError("Claude marketplace plugins points to an unmanaged source")
            enabled_before_update = claude_plugin_enabled(home)
            if enabled_before_update is True and state.get("pluginOwned"):
                run(["claude", "plugin", "uninstall", PLUGIN_ID, "--scope", "user"])
                state["pluginOwned"] = False
            elif enabled_before_update is True:
                raise SetupError("Claude RCC is installed from an unmanaged marketplace source")
            elif enabled_before_update is False:
                raise SetupError("Claude RCC is explicitly disabled; preserving that setting")
            run(["claude", "plugin", "marketplace", "remove", MARKETPLACE, "--scope", "user"])
            state["marketplaceOwned"] = False
            current_sources = []
        if not current_sources:
            run(["claude", "plugin", "marketplace", "add", str(checkout.path), "--scope", "user"])
            state["marketplaceOwned"] = True
            state["marketplaceRoot"] = str(checkout.path)
            current_sources = claude_marketplace_sources(home)
            source_paths = [claude_source_path(item) for item in current_sources]
            if not source_paths or any(path != checkout.path for path in source_paths):
                raise SetupError("Claude did not register the pinned plugins marketplace")
        manifest = load_json(checkout.path / PLUGIN_RELATIVE_PATH / "plugin.json")
        plugin_version = str(manifest.get("version", ""))
        skills_present = claude_skills_present(home, plugin_version)
        if enabled is True and not skills_present:
            if not state.get("pluginOwned"):
                raise SetupError("Claude RCC skills are missing from an unmanaged installation")
            run(["claude", "plugin", "uninstall", PLUGIN_ID, "--scope", "user"])
            enabled = None
        if enabled is not True or not skills_present:
            run(["claude", "plugin", "install", PLUGIN_ID, "--scope", "user"])
            if enabled is not True:
                state["pluginOwned"] = True
        if claude_plugin_enabled(home) is not True or not claude_skills_present(home, plugin_version):
            raise SetupError("Claude did not enable RCC or expose its required skills")
        state["marketplaceRoot"] = str(checkout.path)
        return ComponentResult("Claude Code", "READY", f"{version}; plugins marketplace registered and RCC skills are enabled")
    except (SetupError, OSError, TypeError, ValueError) as exc:
        return ComponentResult("Claude Code", "BLOCKED", str(exc))


def workflows_dir() -> Path:
    settings = os.environ
    try:
        result = run(
            ["systemctl", "--user", "show", "t3code.service", "--property=MainPID", "--value"],
            timeout=5,
            allow_failure=True,
        )
        pid = result.stdout.strip()
        if result.returncode == 0 and re.fullmatch(r"[1-9][0-9]*", pid):
            names = {b"T3CODE_WORKFLOWS", b"T3CODE_HOME", b"HOME"}
            entries = (Path("/proc") / pid / "environ").read_bytes().split(b"\0")
            settings = {
                os.fsdecode(name): os.fsdecode(value)
                for entry in entries
                for name, _, value in [entry.partition(b"=")]
                if name in names
            }
    except (OSError, SetupError):
        pass

    configured = settings.get("T3CODE_WORKFLOWS")
    if configured:
        return canonical_path(configured)
    service_home = Path(settings.get("HOME") or home_path())
    t3_home = Path(settings.get("T3CODE_HOME") or service_home / ".t3").expanduser()
    return (t3_home / "workflows").resolve()


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def workflow_state_path(workflow_root: Path, cache_root: Path) -> Path:
    key = hashlib.sha256(str(workflow_root).encode("utf-8")).hexdigest()[:20]
    return cache_root / "workflow-state" / f"luna-factory-v2-{key}.json"


def staged_v2_files(checkout: PinnedCheckout) -> dict[str, bytes]:
    with tempfile.TemporaryDirectory(prefix="work-jatt-luna-v2-") as temporary:
        staged_root = Path(temporary) / "workflows"
        env = dict(os.environ)
        env["T3CODE_WORKFLOWS"] = str(staged_root)
        result = run(
            ["bash", str(checkout.path / V2_INSTALLER), "--v2", checkout.revision],
            env=env,
        )
        staged: dict[str, bytes] = {}
        for relative in V2_FILES:
            path = staged_root / relative
            if not path.is_file():
                raise SetupError("upstream V2 installer did not stage all three workflow files")
            staged[str(relative)] = path.read_bytes()
        if "Installed opt-in Luna Factory V2" not in result.stdout:
            raise SetupError("upstream V2 installer did not confirm its pinned install")
        return staged


def load_workflow_receipt(path: Path, workflow_root: Path) -> dict[str, Any] | None:
    receipt = load_json(path)
    if not receipt:
        return None
    if not isinstance(receipt, dict) or receipt.get("schemaVersion") != 1:
        raise SetupError("Luna Factory V2 ownership receipt is invalid")
    if receipt.get("workflowRoot") != str(workflow_root):
        raise SetupError("Luna Factory V2 ownership receipt points to another directory")
    files = receipt.get("files")
    if not isinstance(files, dict) or set(files) != {str(path) for path in V2_FILES}:
        raise SetupError("Luna Factory V2 ownership receipt has an unexpected file list")
    for metadata in files.values():
        if not isinstance(metadata, dict) or not re.fullmatch(r"[0-9a-f]{64}", str(metadata.get("sha256", ""))):
            raise SetupError("Luna Factory V2 ownership receipt has an invalid digest")
        if not isinstance(metadata.get("createdByWorkJatt"), bool):
            raise SetupError("Luna Factory V2 ownership receipt has invalid ownership state")
    return receipt


def ensure_t3_v2(checkout: PinnedCheckout, cache_root: Path) -> ComponentResult:
    root = workflows_dir()
    receipt_path = workflow_state_path(root, cache_root)
    try:
        staged = staged_v2_files(checkout)
        receipt = load_workflow_receipt(receipt_path, root)
        previous = receipt["files"] if receipt else {}
        expected_hashes = {
            relative: hashlib.sha256(content).hexdigest()
            for relative, content in staged.items()
        }
        destinations = {relative: root / relative for relative in staged}
        existed_before = {relative: destination.exists() for relative, destination in destinations.items()}

        for relative, destination in destinations.items():
            if destination.is_symlink():
                raise SetupError(f"{relative} is a symlink; preserving it")
            if not destination.exists():
                if receipt and not previous[relative]["createdByWorkJatt"]:
                    raise SetupError(f"{relative} is missing but was not created by Work-JATT; preserving ownership")
                continue
            current_hash = file_hash(destination)
            allowed_hashes = {expected_hashes[relative]}
            if relative in previous:
                allowed_hashes.add(previous[relative]["sha256"])
            if current_hash not in allowed_hashes:
                raise SetupError(f"{relative} has unowned content; preserving it")

        for relative in V2_FILES:
            parent = (root / relative).parent
            if parent != root and parent.is_symlink():
                raise SetupError(f"{parent.name} is a symlink; preserving it")
            parent.mkdir(parents=True, exist_ok=True)

        changed = False
        temporaries: dict[str, Path] = {}
        try:
            for relative, destination in destinations.items():
                if destination.exists() and file_hash(destination) == expected_hashes[relative]:
                    continue
                with tempfile.NamedTemporaryFile(
                    mode="wb",
                    prefix=f".{destination.name}.work-jatt-",
                    dir=destination.parent,
                    delete=False,
                ) as staged_file:
                    staged_file.write(staged[relative])
                    temporaries[relative] = Path(staged_file.name)
                os.chmod(temporaries[relative], 0o644)
            for relative, temporary in temporaries.items():
                os.replace(temporary, destinations[relative])
                changed = True
        finally:
            for temporary in temporaries.values():
                temporary.unlink(missing_ok=True)

        file_state = {}
        for relative, destination in destinations.items():
            if file_hash(destination) != expected_hashes[relative]:
                raise SetupError(f"{relative} did not match the pinned workflow")
            created = bool(previous.get(relative, {}).get("createdByWorkJatt", False))
            if not receipt and not existed_before[relative]:
                created = True
            file_state[relative] = {
                "sha256": expected_hashes[relative],
                "createdByWorkJatt": created,
            }
        save_json(
            receipt_path,
            {
                "schemaVersion": 1,
                "revision": checkout.revision,
                "workflowRoot": str(root),
                "files": file_state,
            },
        )
        detail = f"three pinned files staged in {root}; setup did not start or restart T3"
        return ComponentResult("T3 Workflows", "REPAIRED" if changed else "READY", detail)
    except (OSError, SetupError) as exc:
        return ComponentResult("T3 Workflows", "BLOCKED", str(exc))


def provider_state_path(cache_root: Path) -> Path:
    return cache_root / "setup-state.json"


def load_provider_state(path: Path) -> dict[str, Any]:
    value = load_json(path)
    if not value:
        return {"schemaVersion": 1, "providers": {}}
    if not isinstance(value, dict) or value.get("schemaVersion") != 1:
        raise SetupError("provider ownership state is invalid")
    providers = value.get("providers", {})
    if not isinstance(providers, dict):
        raise SetupError("provider ownership state has an unexpected shape")
    return value


def rollback_workflows(cache_root: Path) -> ComponentResult:
    workflow_state_dir = cache_root / "workflow-state"
    if not workflow_state_dir.exists():
        return ComponentResult("T3 Workflows", "READY", "no Work-JATT-owned workflow files")
    try:
        for receipt_path in workflow_state_dir.glob("luna-factory-v2-*.json"):
            receipt = load_json(receipt_path)
            if not isinstance(receipt, dict) or receipt.get("schemaVersion") != 1:
                raise SetupError(f"{receipt_path.name} is invalid; preserving workflow files")
            root = Path(str(receipt.get("workflowRoot", "")))
            files = receipt.get("files", {})
            if not isinstance(files, dict):
                raise SetupError(f"{receipt_path.name} is invalid; preserving workflow files")
            for relative, metadata in files.items():
                if relative not in {str(path) for path in V2_FILES} or not isinstance(metadata, dict):
                    raise SetupError(f"{receipt_path.name} has an unexpected file list")
                if not metadata.get("createdByWorkJatt"):
                    continue
                target = root / relative
                if not target.exists():
                    continue
                if target.is_symlink() or file_hash(target) != metadata.get("sha256"):
                    raise SetupError(f"{relative} changed since Work-JATT installed it; preserving it")
                target.unlink()
            receipt_path.unlink()
        return ComponentResult("T3 Workflows", "READY", "removed only unchanged files created by Work-JATT")
    except (OSError, SetupError) as exc:
        return ComponentResult("T3 Workflows", "BLOCKED", str(exc))


def rollback_provider(name: str, state: dict[str, Any], cache_root: Path) -> ComponentResult:
    cli = "codex" if name == "Codex" else "claude"
    details = state.get("providers", {}).get(cli, {})
    if not details.get("marketplaceOwned") and not details.get("pluginOwned"):
        return ComponentResult(name, "READY", "no provider state recorded as Work-JATT-owned")
    if not shutil.which(cli):
        return ComponentResult(name, "BLOCKED", f"{cli} CLI is missing; recorded state was preserved")
    try:
        root = details.get("marketplaceRoot")
        current_sources = []
        if cli == "codex":
            marketplaces, plugins = codex_state(home_path())
            current_sources = [
                item for item in marketplaces["marketplaces"]
                if item.get("name") == MARKETPLACE
                and canonical_path(item.get("root", "")) == canonical_path(root or "")
            ]
            if details.get("pluginOwned"):
                installed = [item for item in plugins["installed"] if item.get("pluginId") == PLUGIN_ID]
                if installed:
                    source = installed[0].get("source", {})
                    if source.get("source") != "local" or canonical_path(source.get("path", "")) != canonical_path(root or "") / PLUGIN_RELATIVE_PATH:
                        raise SetupError("Codex RCC source changed; preserving it")
                    run(["codex", "plugin", "remove", PLUGIN_ID])
            if details.get("marketplaceOwned") and current_sources:
                _, plugins = codex_state(home_path())
                dependents = [
                    item for item in plugins["installed"]
                    if item.get("marketplaceName") == MARKETPLACE
                ]
                if dependents:
                    raise SetupError("Codex marketplace has other installed plugins; preserving it")
                run(["codex", "plugin", "marketplace", "remove", MARKETPLACE])
        else:
            home = home_path()
            source_entries = claude_marketplace_sources(home)
            source_paths = [claude_source_path(source) for source in source_entries]
            if any(path is None for path in source_paths):
                raise SetupError("Claude marketplace source is unknown; preserving it")
            expected_root = canonical_path(root) if root else None
            current_sources = [path for path in source_paths if path == expected_root]
            if details.get("pluginOwned") and claude_plugin_enabled(home) is not None:
                if not current_sources:
                    raise SetupError("Claude RCC marketplace source changed; preserving it")
                if not claude_help_supports_user_scope():
                    raise SetupError("Claude CLI no longer documents user-scope plugin commands")
                uninstall_help = run(
                    ["claude", "plugin", "uninstall", "--help"],
                    allow_failure=True,
                )
                if uninstall_help.returncode != 0 or "--scope" not in uninstall_help.stdout or "user" not in uninstall_help.stdout.lower():
                    raise SetupError("Claude CLI does not support user-scope plugin removal")
                run(["claude", "plugin", "uninstall", PLUGIN_ID, "--scope", "user"])
            if details.get("marketplaceOwned") and current_sources:
                if len(current_sources) != len(source_entries):
                    raise SetupError("Claude marketplace source changed; preserving it")
                settings = load_json(settings_path(home))
                enabled = settings.get("enabledPlugins", {})
                dependents = [
                    plugin_id for plugin_id, value in enabled.items()
                    if value and plugin_id.endswith(f"@{MARKETPLACE}") and plugin_id != PLUGIN_ID
                ]
                if dependents:
                    raise SetupError("Claude marketplace has other enabled plugins; preserving it")
                remove_help = run(
                    ["claude", "plugin", "marketplace", "remove", "--help"],
                    allow_failure=True,
                )
                if remove_help.returncode != 0 or "--scope" not in remove_help.stdout or "user" not in remove_help.stdout.lower():
                    raise SetupError("Claude CLI does not support user-scope marketplace removal")
                run(["claude", "plugin", "marketplace", "remove", MARKETPLACE, "--scope", "user"])
        state["providers"][cli] = {
            "marketplaceOwned": False,
            "pluginOwned": False,
            "marketplaceRoot": None,
        }
        save_json(provider_state_path(cache_root), state)
        return ComponentResult(name, "READY", "removed only state recorded as Work-JATT-owned")
    except (OSError, SetupError) as exc:
        return ComponentResult(name, "BLOCKED", str(exc))


def print_results(results: list[ComponentResult]) -> None:
    print("Work-JATT agent workflow setup")
    for result in results:
        print(f"{result.name}: {result.state} - {result.detail}")
        if result.state in {"BLOCKED", "SKIPPED"}:
            print(f"  Repair: {result.repair}")
    print("T3 Labs: enable Settings > Labs > Workflows if the T3 UI does not list Luna Factory V2.")


def main() -> int:
    cache_root = home_path() / ".cache/work-jatt"
    cache_root.mkdir(parents=True, exist_ok=True)
    lock_path = cache_root / "ensure-agent-workflows.lock"
    with lock_path.open("a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if sys.argv[1:] == ["--rollback"]:
            state_path = provider_state_path(cache_root)
            try:
                state = load_provider_state(state_path)
            except SetupError as exc:
                print(f"Provider state: BLOCKED - {exc}")
                return 0
            results = [
                rollback_provider("Codex", state, cache_root),
                rollback_provider("Claude Code", state, cache_root),
                rollback_workflows(cache_root),
            ]
            save_json(state_path, state)
            print_results(results)
            return 0
        if sys.argv[1:]:
            print(f"Usage: {Path(sys.argv[0]).name} [--rollback]")
            return 0
        try:
            revision = read_revision()
            checkout = ensure_checkout(revision, cache_root / "plugins")
            state_path = provider_state_path(cache_root)
            state = load_provider_state(state_path)
        except (OSError, SetupError) as exc:
            detail = str(exc)
            print_results(
                [
                    ComponentResult("Pinned source", "BLOCKED", detail),
                    ComponentResult("Codex", "BLOCKED", "pinned source is unavailable"),
                    ComponentResult("Claude Code", "BLOCKED", "pinned source is unavailable"),
                    ComponentResult("T3 Workflows", "BLOCKED", "pinned source is unavailable"),
                ]
            )
            return 0

        providers = state.setdefault("providers", {})
        codex_state_value = providers.setdefault("codex", {})
        claude_state_value = providers.setdefault("claude", {})
        results = [
            ComponentResult("Pinned source", "READY", f"{revision} at {checkout.path}"),
            ensure_codex(checkout, codex_state_value),
            ensure_claude(checkout, claude_state_value),
            ensure_t3_v2(checkout, cache_root),
        ]
        save_json(state_path, state)
        print_results(results)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
