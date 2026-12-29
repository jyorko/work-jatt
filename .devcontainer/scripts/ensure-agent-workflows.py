#!/usr/bin/env python3
"""Prepare provider skills, tester MCP registration and Luna Factory for this user."""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import tomllib
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
UPSTREAM = "https://github.com/joshyorko/plugins.git"
PSTACK_UPSTREAM = "https://github.com/backnotprop/pstack.git"
TESTER_NAME = "nrt-tester"
TESTER_URL = "http://127.0.0.1:8080/mcp"
MARKETPLACE = "plugins"
PLUGIN_ID = "rcc@plugins"
PLUGIN_RELATIVE_PATH = Path("plugins/rcc")
LUNA_INSTALLER = Path("plugins/luna-factory-t3/install.sh")
LUNA_SKILL = Path("user-skills/luna-factory-t3")
LUNA_REGISTRATIONS = {"luna-factory@1", "luna-factory@2", "luna-factory-v2@2", "luna-factory-v3@3"}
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
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SetupError(f"could not read {path.name}") from exc


def save_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    staged = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with staged.open("x", encoding="utf-8") as output:
            os.fchmod(output.fileno(), 0o600)
            json.dump(value, output, indent=2)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(staged, path)
        directory = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        staged.unlink(missing_ok=True)


def read_revision(lock: str = "plugins.lock") -> str:
    revision = (ROOT / ".devcontainer" / lock).read_text(encoding="utf-8").strip()
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise SetupError(f".devcontainer/{lock} must contain one full lowercase commit SHA")
    return revision


def checked_git(path: Path, *args: str) -> str:
    result = run(["git", "-C", str(path), *args])
    return result.stdout.strip()


def validate_checkout(path: Path, revision: str, upstream: str = UPSTREAM) -> None:
    if path.is_symlink() or not path.is_dir():
        raise SetupError("pinned checkout path is not a managed directory")
    if checked_git(path, "config", "--get", "remote.origin.url") != upstream:
        raise SetupError("pinned checkout has a different origin")
    if checked_git(path, "rev-parse", "HEAD") != revision:
        raise SetupError("pinned checkout has a different revision")
    if checked_git(path, "status", "--porcelain", "--untracked-files=all"):
        raise SetupError("pinned checkout has local changes")

    if upstream == PSTACK_UPSTREAM:
        manifest = load_json(path / "plugin.json")
        if not isinstance(manifest, dict) or manifest.get("name") != "pstack":
            raise SetupError("pinned pstack package metadata is missing")
        for relative in ("skills/bro/SKILL.md", "skills/bro/agents/openai.yaml", "skills/setup-pstack/SKILL.md",
                         "skills/poteto-mode/SKILL.md", "docs/harness/claude-code.md"):
            if not (path / relative).is_file():
                raise SetupError(f"pinned pstack is missing {relative}")
        return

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
    if not (path / LUNA_INSTALLER).is_file():
        raise SetupError("pinned Luna Factory installer is missing")


def ensure_checkout(revision: str, cache_root: Path, upstream: str = UPSTREAM) -> PinnedCheckout:
    cache_root.mkdir(parents=True, exist_ok=True)
    checkout = cache_root / revision
    if checkout.exists() or checkout.is_symlink():
        validate_checkout(checkout, revision, upstream)
        return PinnedCheckout(revision, checkout)

    staged = Path(tempfile.mkdtemp(prefix=f".plugins-{revision}.", dir=cache_root))
    try:
        run(["git", "-C", str(staged), "init", "--quiet"])
        run(["git", "-C", str(staged), "remote", "add", "origin", upstream])
        run(["git", "-C", str(staged), "fetch", "--depth=1", "origin", revision])
        run(["git", "-C", str(staged), "checkout", "--quiet", "--detach", "FETCH_HEAD"])
        validate_checkout(staged, revision, upstream)
        try:
            os.rename(staged, checkout)
        except FileExistsError:
            validate_checkout(checkout, revision, upstream)
        return PinnedCheckout(revision, checkout)
    finally:
        if staged.exists():
            shutil.rmtree(staged, ignore_errors=True)


def canonical_path(value: str | Path) -> Path:
    return Path(value).expanduser().resolve()


@dataclass
class ProviderReceipt:
    path: Path
    profile: Path
    roots: dict[str, str]

    @classmethod
    def load(cls, cli: str, cache_root: Path) -> ProviderReceipt:
        variable = {"codex": "CODEX_HOME", "claude": "CLAUDE_CONFIG_DIR", "copilot": "COPILOT_HOME"}[cli]
        profile = canonical_path(os.environ.get(variable) or home_path() / f".{cli}")
        key = hashlib.sha256(os.fsencode(profile)).hexdigest()
        path = cache_root / "provider-state" / f"{cli}-{key}.json"
        record = load_json(path)
        if not path.exists():
            return cls(path, profile, {})
        if not isinstance(record, dict) or record.get("profile") != str(profile):
            raise SetupError(f"{cli} ownership receipt does not match the active profile")
        roots = record.get("roots")
        if not isinstance(roots, dict) or any(
            key not in {"marketplace", "plugin", TESTER_NAME} or not isinstance(root, str) or not Path(root).is_absolute()
            for key, root in roots.items()
        ):
            raise SetupError(f"{cli} ownership receipt has invalid roots")
        return cls(path, profile, roots)

    def record(self, resource: str, root: Path | None) -> None:
        roots = dict(self.roots)
        if root is None:
            roots.pop(resource, None)
        else:
            roots[resource] = str(root)
        if roots != self.roots:
            save_json(self.path, {"profile": str(self.profile), "roots": roots})
            self.roots = roots

    def owns(self, resource: str, root: Path) -> bool:
        return self.roots.get(resource) == str(root)


def parse_json_output(result: subprocess.CompletedProcess[str], label: str) -> dict[str, Any]:
    try:
        value = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise SetupError(f"{label} returned invalid JSON") from exc
    if not isinstance(value, dict):
        raise SetupError(f"{label} returned an unexpected response")
    return value


def codex_state() -> tuple[dict[str, Any], dict[str, Any]]:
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


def codex_skills_present(plugin: dict[str, Any], profile: Path) -> bool:
    version = str(plugin.get("version", ""))
    if not re.fullmatch(r"[0-9A-Za-z._-]+", version):
        raise SetupError("Codex RCC plugin version is missing")
    skills = profile / "plugins/cache/plugins/rcc" / version / "skills"
    return all((skills / skill).is_file() for skill in SKILL_FILES)


def ensure_codex(checkout: PinnedCheckout, cache_root: Path) -> ComponentResult:
    if not shutil.which("codex"):
        return ComponentResult("Codex", "SKIPPED", "codex CLI is not installed")
    try:
        version = run(["codex", "--version"]).stdout.strip()
        receipt = ProviderReceipt.load("codex", cache_root)
        marketplaces, plugins = codex_state()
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
            old_root = receipt.roots.get("plugin")
            if not old_root or codex_package_path(plugin) != Path(old_root) / PLUGIN_RELATIVE_PATH:
                raise SetupError("Codex rcc@plugins points to an unmanaged package source")

        existing = codex_marketplace_entry(marketplaces)
        if (
            plugin
            and codex_package_path(plugin) != checkout.path / PLUGIN_RELATIVE_PATH
            and existing
            and canonical_path(existing.get("root", "")) == checkout.path
        ):
            run(["codex", "plugin", "remove", PLUGIN_ID])
            receipt.record("plugin", None)
            plugin = None
        if existing and canonical_path(existing.get("root", "")) != checkout.path:
            old_root = canonical_path(existing["root"])
            if not receipt.owns("marketplace", old_root):
                raise SetupError("Codex marketplace plugins points to an unmanaged source")
            dependents = [
                item for item in plugins["installed"]
                if item.get("marketplaceName") == MARKETPLACE
            ]
            unmanaged = [item for item in dependents if item.get("pluginId") != PLUGIN_ID]
            if unmanaged or (plugin and not receipt.owns("plugin", old_root)):
                raise SetupError("Codex marketplace plugins has unmanaged installed plugins")
            if plugin:
                run(["codex", "plugin", "remove", PLUGIN_ID])
                receipt.record("plugin", None)
                plugin = None
            run(["codex", "plugin", "marketplace", "remove", MARKETPLACE])
            receipt.record("marketplace", None)
            existing = None

        if not existing:
            receipt.record("marketplace", checkout.path)
            run(["codex", "plugin", "marketplace", "add", str(checkout.path), "--json"])
            marketplaces, _ = codex_state()
            existing = codex_marketplace_entry(marketplaces)
            if existing is None or canonical_path(existing.get("root", "")) != checkout.path:
                raise SetupError("Codex did not register the pinned plugins marketplace")
        if plugin and not codex_skills_present(plugin, receipt.profile):
            if not receipt.owns("plugin", checkout.path):
                raise SetupError("Codex RCC skills are missing from an unmanaged installation")
            run(["codex", "plugin", "remove", PLUGIN_ID])
            plugin = None
        if plugin is None:
            receipt.record("plugin", checkout.path)
            run(["codex", "plugin", "add", PLUGIN_ID, "--json"])
            _, plugins = codex_state()
            installed = [item for item in plugins["installed"] if item.get("pluginId") == PLUGIN_ID]
            if len(installed) != 1 or not installed[0].get("enabled", False):
                raise SetupError("Codex did not enable rcc@plugins")
            plugin = installed[0]
        if codex_package_path(plugin) != checkout.path / PLUGIN_RELATIVE_PATH or not codex_skills_present(plugin, receipt.profile):
            raise SetupError("Codex did not install the pinned RCC skills")
        return ComponentResult("Codex", "READY", f"{version}; plugins marketplace registered and RCC skills are enabled")
    except (SetupError, OSError, KeyError, TypeError, ValueError) as exc:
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


def claude_has_dependents() -> bool:
    installed = json.loads(run(["claude", "plugin", "list", "--json"]).stdout)
    if not isinstance(installed, list):
        raise SetupError("Claude plugin list has an unexpected shape")
    return any(
        item["id"].endswith(f"@{MARKETPLACE}") and (item["id"] != PLUGIN_ID or item.get("scope") != "user")
        for item in installed
    )


def remove_claude_marketplace(home: Path, receipt: ProviderReceipt) -> None:
    if MARKETPLACE in load_json(settings_path(home)).get("extraKnownMarketplaces", {}):
        run(["claude", "plugin", "marketplace", "remove", MARKETPLACE, "--scope", "user"])
    listed = json.loads(run(["claude", "plugin", "marketplace", "list", "--json"]).stdout)
    if not isinstance(listed, list):
        raise SetupError("Claude marketplace list has an unexpected shape")
    if claude_marketplace_sources(home) or any(item["name"] == MARKETPLACE for item in listed):
        raise SetupError("Claude still lists the marketplace after user-scope removal; ownership retained")
    receipt.record("marketplace", None)


def ensure_claude(checkout: PinnedCheckout, cache_root: Path) -> ComponentResult:
    if not shutil.which("claude"):
        return ComponentResult("Claude Code", "SKIPPED", "claude CLI is not installed")
    try:
        version = run(["claude", "--version"]).stdout.strip()
        if not claude_help_supports_user_scope():
            raise SetupError("installed Claude CLI does not document unattended user-scope plugin commands")
        home = home_path()
        receipt = ProviderReceipt.load("claude", cache_root)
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
            old_path = source_paths[0]
            if not receipt.owns("marketplace", old_path) or any(path != old_path for path in source_paths):
                raise SetupError("Claude marketplace plugins points to an unmanaged source")
            if claude_has_dependents():
                raise SetupError("Claude marketplace plugins has other installed plugins")
            if enabled is True:
                if not receipt.owns("plugin", old_path):
                    raise SetupError("Claude RCC is installed from an unmanaged marketplace source")
                run(["claude", "plugin", "uninstall", PLUGIN_ID, "--scope", "user"])
                receipt.record("plugin", None)
            remove_claude_marketplace(home, receipt)
            current_sources = []
        if not current_sources:
            receipt.record("marketplace", checkout.path)
            run(["claude", "plugin", "marketplace", "add", str(checkout.path), "--scope", "user"])
            current_sources = claude_marketplace_sources(home)
            source_paths = [claude_source_path(item) for item in current_sources]
            if not source_paths or any(path != checkout.path for path in source_paths):
                raise SetupError("Claude did not register the pinned plugins marketplace")
        manifest = load_json(checkout.path / PLUGIN_RELATIVE_PATH / "plugin.json")
        plugin_version = str(manifest.get("version", ""))
        skills_present = claude_skills_present(home, plugin_version)
        enabled = claude_plugin_enabled(home)
        if enabled is False:
            return ComponentResult("Claude Code", "SKIPPED", f"{version}; rcc@plugins is explicitly disabled")
        if enabled is True and not skills_present:
            if not receipt.owns("plugin", checkout.path):
                raise SetupError("Claude RCC skills are missing from an unmanaged installation")
            run(["claude", "plugin", "uninstall", PLUGIN_ID, "--scope", "user"])
            enabled = None
        if enabled is not True or not skills_present:
            receipt.record("plugin", checkout.path)
            run(["claude", "plugin", "install", PLUGIN_ID, "--scope", "user"])
        if claude_plugin_enabled(home) is not True or not claude_skills_present(home, plugin_version):
            raise SetupError("Claude did not enable RCC or expose its required skills")
        return ComponentResult("Claude Code", "READY", f"{version}; plugins marketplace registered and RCC skills are enabled")
    except (SetupError, OSError, KeyError, TypeError, ValueError) as exc:
        return ComponentResult("Claude Code", "BLOCKED", str(exc))


def service_pid() -> int | None:
    try:
        result = run(["systemctl", "--user", "show", "t3code.service", "--property=MainPID", "--value"],
                     timeout=5, allow_failure=True)
    except SetupError:
        return None
    pid = result.stdout.strip()
    return int(pid) if result.returncode == 0 and pid.isdecimal() else None


def workflow_paths(pid: int | None = None) -> tuple[Path, Path, Path]:
    settings = os.environ
    if pid:
        names = {b"T3CODE_WORKFLOWS", b"T3CODE_HOME", b"HOME"}
        entries = (Path("/proc") / str(pid) / "environ").read_bytes().split(b"\0")
        settings = {
            os.fsdecode(name): os.fsdecode(value)
            for entry in entries
            for name, _, value in [entry.partition(b"=")]
            if name in names
        }

    service_home = Path(settings.get("HOME") or home_path())
    t3_home = canonical_path(settings.get("T3CODE_HOME") or service_home / ".t3")
    root = canonical_path(settings.get("T3CODE_WORKFLOWS") or t3_home / "workflows")
    return root, t3_home / "userdata/settings.json", service_home


_T3_EVENT = re.compile(r"^\[(\d\d:\d\d:\d\d\.\d{3})\] \w+ \(#\d+\): ([^\r\n]+)", re.M)


def registration_from_log(text: str, root: Path, started: float, modified: float, fresh: bool) -> str | None:
    """Read the packaged T3 logger's records, including multiline registry lists."""
    text = re.sub(r"\x1b\[[\d;]*m", "", text)
    events = list(_T3_EVENT.finditer(text))
    status = None
    current = fresh
    for index, event in enumerate(events):
        message = event[2].strip()
        # Restarts against an up-to-date database can skip the migration event.
        listening = message.startswith(("Listening on http://", "Listening on https://"))
        if message == "Running database migrations" or listening:
            clock = datetime.strptime(event[1], "%H:%M:%S.%f").time()
            start = datetime.fromtimestamp(started)
            stamp = datetime.combine(start.date(), clock)
            if stamp < start - timedelta(hours=12):
                stamp += timedelta(days=1)
            # The native service appends to a log shared by prior invocations.
            matches = fresh or (started <= modified and -0.1 <= stamp.timestamp() - started <= 120)
            if not (listening and current and matches):
                status = None
            current = matches
        if not current:
            continue
        if message in {"Workflows are off", "Workflows did not start"}:
            status = "OFF"
        elif message == "Workflows are on" and status == "OFF":
            status = None
        elif message == "Workflows registered":
            end = events[index + 1].start() if index + 1 < len(events) else len(text)
            body = text[event.end():end]
            status = None
            directory = re.search(r"""directory:\s*(['"])(.*?)\1""", body)
            tags = re.search(r"workflows:\s*\[([^]]*)\]", body, re.S)
            if directory and directory[2] == str(root) and tags:
                names = set(re.findall(r"""['"]([^'"]+)['"]""", tags[1]))
                status = "REGISTERED" if LUNA_REGISTRATIONS <= names else "ABSENT"
        elif message in {"Workflow definitions have problems", "Some workflow definition changes were not taken"}:
            status = None
    return status


def workflow_registration(pid: int | None, root: Path, before: os.stat_result | None, changed: bool) -> ComponentResult:
    name = "T3 registration"
    if not pid:
        return ComponentResult(name, "INACTIVE" if pid == 0 else "UNVERIFIED", "no running service PID was reported")
    try:
        proc = Path("/proc") / str(pid)
        ticks = int((proc / "stat").read_text().rsplit(")", 1)[1].split()[19])
        started = time.time() - time.clock_gettime(time.CLOCK_BOOTTIME) + ticks / os.sysconf("SC_CLK_TCK")
        log = proc / "fd/1"
        if not stat.S_ISREG(log.stat().st_mode):
            raise SetupError("service output is not a regular log file")
        deadline = time.monotonic() + (2 if changed else 0)
        while True:
            with log.open("rb") as source:
                info = os.fstat(source.fileno())
                offset = max(0, info.st_size - 1024 * 1024)
                fresh = changed and before is not None and os.path.samestat(before, info)
                if fresh:
                    offset = max(offset, before.st_size)
                source.seek(offset)
                status = registration_from_log(source.read(1024 * 1024).decode(errors="replace"),
                                               root, started, info.st_mtime, fresh)
            if status in {"REGISTERED", "OFF"} or time.monotonic() >= deadline:
                break
            time.sleep(0.15)
        if service_pid() == pid:
            if status:
                detail = f"latest workflow report from t3code.service PID {pid}"
                if status in {"REGISTERED", "ABSENT"}:
                    detail += " for " + ", ".join(sorted(LUNA_REGISTRATIONS))
                return ComponentResult(name, status, detail)
            _, config, _ = workflow_paths(pid)
            settings = load_json(config)
            if isinstance(settings, dict) and settings.get("workflowsEnabled") is False:
                return ComponentResult(name, "CONFIGURED_OFF", "Workflows is disabled in the service's settings")
    except (OSError, ValueError, SetupError) as exc:
        return ComponentResult(name, "UNVERIFIED", str(exc))
    return ComponentResult(name, "UNVERIFIED", "no matching registration report from the running service")


def setup_workflows(checkout: PinnedCheckout, cache_root: Path) -> list[ComponentResult]:
    pid = service_pid()
    try:
        root, _, service_home = workflow_paths(pid)
    except OSError:
        return [ComponentResult("T3 Workflows", "BLOCKED", "could not read the running service's workflow location"),
                ComponentResult("T3 registration", "UNVERIFIED", "service environment unavailable")]
    try:
        before = (Path("/proc") / str(pid) / "fd/1").stat() if pid else None
    except OSError:
        before = None
    staged = ensure_luna_workflows(checkout, cache_root, root, service_home)
    return [staged, workflow_registration(pid, root, before, staged.state == "REPAIRED")]


def file_hash(path: Path) -> str:
    with path.open("rb") as source:
        return stream_hash(source)


def stream_hash(source) -> str:
    digest = hashlib.sha256()
    for block in iter(lambda: source.read(1024 * 1024), b""):
        digest.update(block)
    return digest.hexdigest()


def workflow_state_path(workflow_root: Path, user_home: Path, cache_root: Path) -> Path:
    key = hashlib.sha256(f"{workflow_root}\0{user_home}".encode("utf-8")).hexdigest()[:20]
    # Retain the original receipt path so existing installations keep ownership.
    return cache_root / "workflow-state" / f"luna-factory-v1-{key}.json"


def workflow_destination(workflow_root: Path, user_home: Path, relative: str) -> Path:
    path = Path(relative)
    if (not path.parts or path.is_absolute() or path.as_posix() != relative
            or ".." in path.parts or "\0" in relative):
        raise SetupError("unsafe Luna Factory file path")
    if path.parts[0] == "user-skills":
        if len(path.parts) < 3 or path.parts[1] != "luna-factory-t3":
            raise SetupError("unexpected Luna Factory skill path")
        return user_home / ".agents/skills" / path.relative_to("user-skills")
    return workflow_root / path


def staged_luna_files(checkout: PinnedCheckout) -> dict[str, bytes]:
    """Run the pinned official installer in isolation and publish its entire bundle."""
    with tempfile.TemporaryDirectory(prefix="work-jatt-luna-") as temporary:
        stage = Path(temporary)
        home = stage / "home"
        home.mkdir()
        workflows = stage / "workflows"
        skill = stage / LUNA_SKILL
        env = dict(os.environ, HOME=str(home), T3CODE_HOME=str(home / ".t3"),
                   T3CODE_WORKFLOWS=str(workflows), LUNA_FACTORY_T3_SKILL_DIR=str(skill))
        result = run(["bash", str(checkout.path / LUNA_INSTALLER), checkout.revision], env=env)
        if f"Installed Luna Factory for T3 at {checkout.revision}" not in result.stdout.splitlines():
            raise SetupError("upstream installer did not confirm the pinned revision")
        staged: dict[str, bytes] = {}
        for directory, prefix in ((workflows, Path()), (skill, LUNA_SKILL)):
            if not directory.is_dir() or directory.resolve() != directory:
                raise SetupError("upstream installer did not create the expected directories")
            for path in sorted(directory.rglob("*")):
                if path.is_symlink() or not (path.is_dir() or path.is_file()):
                    raise SetupError("unexpected link or special file in Luna Factory installation")
                if path.is_dir():
                    continue
                name = str(prefix / path.relative_to(directory))
                if directory == workflows and Path(name).parts[0] == "user-skills":
                    raise SetupError("workflow and skill destinations overlap")
                staged[name] = path.read_bytes()

        required = (str(LUNA_SKILL / "SKILL.md"), "luna-factory-policy/SKILL.md",
                    "luna-factory-policy/references/routing-and-evidence.md")
        if any(not staged.get(name) for name in required):
            raise SetupError("pinned Luna Factory skill or policy is incomplete")
        source = checkout.path / LUNA_INSTALLER.parent / "workflows"
        for path in source.rglob("*.ts"):
            name = str(path.relative_to(source))
            if staged.get(name) != path.read_bytes():
                raise SetupError(f"upstream installer omitted or changed {name}")
        declared = {
            f"{name}@{version}"
            for path, content in staged.items() if "/" not in path and path.endswith(".ts")
            for name, version in re.findall(
                r"""\bworkflow\s*\(\s*['"]([^'"]+)['"]\s*,\s*\{\s*version\s*:\s*(\d+)\b""",
                content.decode("utf-8"),
            )
        }
        missing = LUNA_REGISTRATIONS - declared
        if missing:
            raise SetupError("missing Luna Factory definitions: " + ", ".join(sorted(missing)))
        # T3 watches top-level entrypoints. Install dependencies first on every upgrade.
        order = sorted(staged, key=lambda name: "/" not in name and name.endswith(".ts"))
        return {name: staged[name] for name in order}


def load_workflow_receipt(path: Path, workflow_root: Path, user_home: Path) -> dict[str, Any] | None:
    receipt = load_json(path)
    if not receipt:
        return None
    if not isinstance(receipt, dict) or receipt.get("schemaVersion") != 1:
        raise SetupError("Luna Factory ownership receipt is invalid")
    if receipt.get("workflowRoot") != str(workflow_root) or receipt.get("userHome") != str(user_home):
        raise SetupError("Luna Factory ownership receipt points to another directory")
    files = receipt.get("files")
    if not isinstance(files, dict) or not files:
        raise SetupError("Luna Factory ownership receipt has an unexpected file list")
    for relative, metadata in files.items():
        workflow_destination(workflow_root, user_home, relative)
        if not isinstance(metadata, dict) or any(
            not re.fullmatch(r"[0-9a-f]{64}", str(digest))
            for digest in (metadata.get("sha256"), metadata.get("previousSha256", metadata.get("sha256")))
        ):
            raise SetupError("Luna Factory ownership receipt has an invalid digest")
        if not isinstance(metadata.get("createdByWorkJatt"), bool):
            raise SetupError("Luna Factory ownership receipt has invalid ownership state")
    return receipt


def ensure_luna_workflows(
    checkout: PinnedCheckout,
    cache_root: Path,
    root: Path | None = None,
    user_home: Path | None = None,
) -> ComponentResult:
    try:
        root = root or workflow_paths()[0]
        user_home = user_home or home_path()
        receipt_path = workflow_state_path(root, user_home, cache_root)
        staged = staged_luna_files(checkout)
        receipt = load_workflow_receipt(receipt_path, root, user_home)
        previous = receipt["files"] if receipt else {}
        expected_hashes = {
            relative: hashlib.sha256(content).hexdigest()
            for relative, content in staged.items()
        }
        destinations = {relative: workflow_destination(root, user_home, relative) for relative in staged}
        # Retired helpers can still be referenced by historical runs.
        files = {key: meta for key, meta in previous.items() if key not in staged}
        missing = set()
        for relative, destination in destinations.items():
            if destination.parent.resolve() != destination.parent or destination.is_symlink():
                raise SetupError(f"{relative} uses a symlink; preserving it")
            old = previous.get(relative, {})
            present = destination.exists()
            if present and not destination.is_file():
                raise SetupError(f"{relative} is not a regular file; preserving it")
            owned = old.get("createdByWorkJatt", not present)
            expected = expected_hashes[relative]
            files[relative] = {"sha256": expected, "createdByWorkJatt": owned}
            if not present:
                if not owned:
                    raise SetupError(f"{relative} is missing but was not created by Work-JATT; preserving ownership")
                missing.add(relative)
                continue
            current_hash = file_hash(destination)
            if "creatingInode" in old and inode_id(destination.stat()) != old["creatingInode"]:
                owned = files[relative]["createdByWorkJatt"] = False
            if current_hash != expected:
                if not owned or current_hash not in (old.get("sha256"), old.get("previousSha256")):
                    raise SetupError(f"{relative} has unowned content; preserving it")
                files[relative]["previousSha256"] = current_hash

        for destination in destinations.values():
            parent = destination.parent
            if parent != root and parent.is_symlink():
                raise SetupError(f"{parent.name} is a symlink; preserving it")
            parent.mkdir(parents=True, exist_ok=True)

        temporaries: dict[str, Path] = {}
        intent = {
            "schemaVersion": 1,
            "revision": checkout.revision,
            "workflowRoot": str(root),
            "userHome": str(user_home),
            "files": files,
        }
        try:
            for relative, destination in destinations.items():
                if relative not in missing and "previousSha256" not in files[relative]:
                    continue
                with tempfile.NamedTemporaryFile(
                    mode="wb",
                    prefix=f".{destination.name}.work-jatt-",
                    dir=destination.parent,
                    delete=False,
                ) as staged_file:
                    staged_file.write(staged[relative])
                    staged_file.flush()
                    os.fsync(staged_file.fileno())
                    temporaries[relative] = Path(staged_file.name)
                os.chmod(temporaries[relative], 0o644)
                if relative in missing:
                    files[relative]["creatingInode"] = inode_id(temporaries[relative].stat())
            if intent != receipt:
                save_json(receipt_path, intent)
            for relative, temporary in temporaries.items():
                destination = destinations[relative]
                if relative in missing:
                    os.link(temporary, destination)
                elif file_hash(destination) == files[relative]["previousSha256"]:
                    os.replace(temporary, destination)
                else:
                    raise SetupError(f"{relative} changed during setup; preserving it")
        finally:
            for temporary in temporaries.values():
                temporary.unlink(missing_ok=True)

        for relative, destination in destinations.items():
            if file_hash(destination) != expected_hashes[relative]:
                raise SetupError(f"{relative} did not match the pinned workflow")
            files[relative].pop("previousSha256", None)
            files[relative].pop("creatingInode", None)
        if temporaries:
            save_json(receipt_path, intent)
        detail = f"{len(staged)} pinned Luna Factory files staged in {root} and {user_home}/.agents/skills"
        return ComponentResult("T3 Workflows", "REPAIRED" if temporaries else "READY", detail)
    except (OSError, SetupError) as exc:
        return ComponentResult("T3 Workflows", "BLOCKED", str(exc))


def inode_id(info: os.stat_result) -> list[int]:
    return [info.st_dev, info.st_ino]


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


def legacy_provider_receipts(cache_root: Path, bind: str | None = None) -> list[ComponentResult]:
    legacy_path = cache_root / "setup-state.json"
    state = load_provider_state(legacy_path)
    results = []
    for cli, old in list(state.get("providers", {}).items()):
        if cli not in {"codex", "claude"} or not isinstance(old, dict):
            raise SetupError("unknown provider in legacy ownership receipt")
        roots = {}
        if old.get("marketplaceOwned"):
            roots["marketplace"] = old.get("marketplaceRoot")
        if old.get("pluginOwned"):
            roots["plugin"] = old.get("pluginRoot", old.get("marketplaceRoot"))
        if not roots:
            continue
        if cli != bind:
            results.append(ComponentResult(
                f"Legacy {cli} receipt", "SKIPPED", "the original profile was not recorded",
                f"From the original profile, run {REPAIR} --bind-legacy-profile {cli}",
            ))
            continue
        receipt = ProviderReceipt.load(cli, cache_root)
        for key, root in roots.items():
            if not isinstance(root, str) or not Path(root).is_absolute() or receipt.roots.get(key, root) != root:
                raise SetupError("legacy provider ownership conflicts with the current receipt")
        for key, root in roots.items():
            receipt.record(key, Path(root))
        del state["providers"][cli]
        save_json(legacy_path, state)
        results.append(ComponentResult(cli, "READY", f"bound legacy ownership to {receipt.profile}"))
    return results


@contextmanager
def open_workflow_parent(parent: Path):
    # Pin every directory by descriptor so a relink cannot redirect an unlink.
    if not parent.is_absolute() or ".." in parent.parts:
        raise SetupError("workflow receipt contains an invalid path")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as stack:
        fd = os.open(parent.anchor, flags)
        stack.callback(os.close, fd)
        for part in parent.parts[1:]:
            fd = os.open(part, flags, dir_fd=fd)
            stack.callback(os.close, fd)
        yield fd


def rollback_workflows(cache_root: Path) -> ComponentResult:
    try:
        for receipt_path in (cache_root / "workflow-state").glob("luna-factory-v1-*.json"):
            data = load_json(receipt_path)
            if not isinstance(data, dict) or not all(
                isinstance(data.get(key), str) for key in ("workflowRoot", "userHome")
            ):
                raise SetupError("invalid workflow receipt")
            root = Path(data["workflowRoot"])
            user_home = Path(data["userHome"])
            if (
                not root.is_absolute()
                or not user_home.is_absolute()
                or workflow_state_path(root, user_home, cache_root) != receipt_path
            ):
                raise SetupError("workflow receipt does not match its directory")
            receipt = load_workflow_receipt(receipt_path, root, user_home)
            with ExitStack() as stack:
                removals = []
                for relative, meta in receipt["files"].items():
                    if not meta["createdByWorkJatt"]:
                        continue
                    target = workflow_destination(root, user_home, relative)
                    try:
                        parent = stack.enter_context(open_workflow_parent(target.parent))
                        fd = os.open(target.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
                    except FileNotFoundError:
                        continue
                    with os.fdopen(fd, "rb") as source:
                        info = os.fstat(fd)
                        if not stat.S_ISREG(info.st_mode):
                            raise SetupError(f"{relative} is no longer a regular file")
                        if "creatingInode" in meta and inode_id(info) != meta["creatingInode"]:
                            continue  # A user's file won the race with the pending creation.
                        digest = stream_hash(source)
                        if digest not in (meta["sha256"], meta.get("previousSha256")):
                            raise SetupError(f"{relative} changed since installation; preserving it")
                        removals.append((parent, target.name, info))
                for parent, name, info in removals:
                    current = os.stat(name, dir_fd=parent, follow_symlinks=False)
                    if inode_id(current) != inode_id(info) or current.st_ctime_ns != info.st_ctime_ns:
                        raise SetupError(f"{name} changed during rollback; preserving it")
                    os.unlink(name, dir_fd=parent)
            receipt_path.unlink()
        return ComponentResult("T3 Workflows", "READY", "removed unchanged Luna Factory files created by Work-JATT")
    except (OSError, SetupError) as exc:
        return ComponentResult("T3 Workflows", "BLOCKED", str(exc))


def rollback_provider(name: str, cache_root: Path) -> ComponentResult:
    cli = "codex" if name == "Codex" else "claude"
    try:
        receipt = ProviderReceipt.load(cli, cache_root)
        if not {"marketplace", "plugin"}.intersection(receipt.roots):
            return ComponentResult(name, "READY", "no owned entries in this profile")
        if not shutil.which(cli):
            raise SetupError(f"{cli} CLI is missing; recorded state was preserved")
        market = receipt.roots.get("marketplace")
        package = receipt.roots.get("plugin")
        if cli == "codex":
            marketplaces, plugins = codex_state()
            entry = codex_marketplace_entry(marketplaces)
            if market and entry and canonical_path(entry["root"]) != Path(market):
                raise SetupError("Codex marketplace source changed; preserving it")
            installed = [item for item in plugins["installed"] if item.get("pluginId") == PLUGIN_ID]
            if any(not item.get("enabled") for item in installed):
                return ComponentResult(name, "SKIPPED", "preserved explicitly disabled RCC and its marketplace")
            if package and installed:
                if len(installed) != 1 or codex_package_path(installed[0]) != Path(package) / PLUGIN_RELATIVE_PATH:
                    raise SetupError("Codex RCC source changed; preserving it")
                run(["codex", "plugin", "remove", PLUGIN_ID])
                _, plugins = codex_state()
                if any(item.get("pluginId") == PLUGIN_ID for item in plugins["installed"]):
                    raise SetupError("Codex still lists RCC after removal")
            receipt.record("plugin", None)
            if market and entry:
                if any(item.get("marketplaceName") == MARKETPLACE for item in plugins["installed"]):
                    raise SetupError("Codex marketplace has other installed plugins; preserving it")
                run(["codex", "plugin", "marketplace", "remove", MARKETPLACE])
                if codex_marketplace_entry(codex_state()[0]):
                    raise SetupError("Codex still lists the marketplace after removal")
        else:
            home = home_path()
            sources = [claude_source_path(item) for item in claude_marketplace_sources(home)]
            expected = Path(market or package)
            if any(path != expected for path in sources):
                raise SetupError("Claude marketplace source changed; preserving it")
            enabled = claude_plugin_enabled(home)
            if enabled is False:
                return ComponentResult(name, "SKIPPED", "preserved explicitly disabled RCC and its marketplace")
            if package and enabled is True:
                if not sources or expected != Path(package):
                    raise SetupError("Claude RCC source changed; preserving it")
                run(["claude", "plugin", "uninstall", PLUGIN_ID, "--scope", "user"])
                if claude_plugin_enabled(home) is True:
                    raise SetupError("Claude still has RCC enabled after removal")
            receipt.record("plugin", None)
            if market:
                if claude_has_dependents():
                    raise SetupError("Claude marketplace has other installed plugins; preserving it")
                remove_claude_marketplace(home, receipt)
        receipt.record("marketplace", None)
        return ComponentResult(name, "READY", "removed owned entries from this profile")
    except (OSError, SetupError, ValueError, KeyError, TypeError) as exc:
        return ComponentResult(name, "BLOCKED", str(exc))


def tester_entry(path: Path, cli: str) -> dict[str, Any] | None:
    """Inspect the user file without starting any MCP servers or listing credentials."""
    if path.is_symlink():
        raise SetupError("preserved symlinked user configuration")
    if not path.exists():
        return None
    if cli == "codex":
        try:
            config = tomllib.loads(path.read_text(encoding="utf-8"))
        except ValueError as exc:
            raise SetupError("could not parse Codex user configuration") from exc
        key = "mcp_servers"
    else:
        config = load_json(path)
        key = "mcpServers"
    if not isinstance(config, dict) or not isinstance(config.get(key, {}), dict):
        raise SetupError("invalid user MCP configuration")
    servers = config.get(key, {})
    if TESTER_NAME in servers and not isinstance(servers[TESTER_NAME], dict):
        raise SetupError("invalid nrt-tester entry")
    return servers.get(TESTER_NAME)


def configure_tester(cli: str, cache_root: Path, rollback: bool) -> ComponentResult:
    name = f"{cli} tester MCP"
    try:
        receipt = ProviderReceipt.load(cli, cache_root)
        expected: dict[str, Any] = {"url": TESTER_URL}
        if cli == "codex":
            path = receipt.profile / "config.toml"
            add = ["add", TESTER_NAME, "--url", TESTER_URL]
            remove = ["remove", TESTER_NAME]
        elif cli == "copilot":
            path = receipt.profile / "mcp-config.json"
            expected.update(type="http", tools=["*"])
            add = ["add", "--transport", "http", TESTER_NAME, TESTER_URL]
            remove = ["remove", TESTER_NAME]
        else:
            directory = receipt.profile if os.environ.get("CLAUDE_CONFIG_DIR") else home_path()
            path = directory / ".claude.json"
            expected["type"] = "http"
            add = ["add", "--scope", "user", "--transport", "http", TESTER_NAME, TESTER_URL]
            remove = ["remove", "--scope", "user", TESTER_NAME]

        if rollback and not receipt.owns(TESTER_NAME, path):
            return ComponentResult(name, "READY", "no owned registration in this profile")
        current = tester_entry(path, cli)
        if current is not None and current != expected:
            return ComponentResult(name, "SKIPPED", "preserved customized nrt-tester entry")
        desired = None if rollback else expected
        if current != desired:
            if cli == "copilot" and not shutil.which(cli):
                # Copilot can arrive with the editor after postStart.
                config = load_json(path)
                servers = config.setdefault("mcpServers", {})
                if servers.get(TESTER_NAME) != current:
                    raise SetupError("Copilot configuration changed during setup")
                if rollback:
                    del servers[TESTER_NAME]
                else:
                    servers[TESTER_NAME] = expected
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                save_json(path, config)
            else:
                command = remove if rollback else add
                run([cli, "mcp", *command])
            if tester_entry(path, cli) != desired:
                raise SetupError("could not verify user registration")
            if not rollback:
                receipt.record(TESTER_NAME, path)
        if rollback:
            receipt.record(TESTER_NAME, None)
            return ComponentResult(name, "READY", "removed owned registration")
        return ComponentResult(name, "READY", f"{TESTER_NAME} registered at {TESTER_URL}")
    except (OSError, SetupError) as exc:
        return ComponentResult(name, "BLOCKED", str(exc))


def pstack_profile(
    profile: Path, models: Path, cache_root: Path, checkout: PinnedCheckout | None
) -> ComponentResult:
    """A missing checkout requests offline rollback. Never adopt an existing file."""
    name = f"pstack in {profile}"
    state_path = cache_root / "pstack-state" / (hashlib.sha256(os.fsencode(profile)).hexdigest() + ".json")
    state = load_json(state_path)
    if not isinstance(state, dict) or state.get("profile", str(profile)) != str(profile):
        raise SetupError("pstack ownership receipt does not match the active profile")
    old_links = state.get("links", {})
    if not isinstance(old_links, dict) or any(
        not re.fullmatch(r"[a-z0-9-]+", key)
        or not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{40}", value)
        for key, value in old_links.items()
    ):
        raise SetupError("invalid pstack skill receipt")

    skills = profile / "skills"
    if skills.is_symlink() or models.parent.is_symlink() or profile.is_symlink():
        raise SetupError("preserved symlinked pstack destination")
    wanted = {}
    if checkout:
        skills.mkdir(parents=True, exist_ok=True)
        wanted = {path.parent.name: path.parent for path in (checkout.path / "skills").glob("*/SKILL.md")}
    links = {}
    conflicts = []
    for skill in sorted(wanted.keys() | old_links.keys()):
        destination = skills / skill
        source = wanted.get(skill)
        previous = old_links.get(skill)
        if previous and destination.is_symlink():
            old_source = cache_root / "pstack" / previous / "skills" / skill
            if destination.readlink() == old_source:
                if source == old_source:
                    links[skill] = previous
                    continue
                destination.unlink()
        if source is None:
            continue
        if destination.is_symlink() or destination.exists():
            if not destination.is_symlink() or destination.readlink() != source:
                conflicts.append(skill)
            continue
        destination.symlink_to(source, target_is_directory=True)
        links[skill] = checkout.revision

    model_digest = state.get("modelDigest")
    if checkout and not models.is_symlink() and not models.exists():
        content = (ROOT / ".devcontainer/pstack-models.md").read_bytes()
        models.parent.mkdir(parents=True, exist_ok=True)
        with models.open("xb") as output:
            output.write(content)
        model_digest = hashlib.sha256(content).hexdigest()
    if not checkout:
        if model_digest and not models.is_symlink() and models.is_file() and file_hash(models) == model_digest:
            models.unlink()
        state_path.unlink(missing_ok=True)
        return ComponentResult(name, "READY", "removed unchanged managed links and model defaults")

    updated = {"profile": str(profile), "links": links, "modelDigest": model_digest}
    if updated != state:
        save_json(state_path, updated)
    detail = f"{len(wanted) - len(conflicts)} skills at {checkout.revision[:12]}"
    if profile == home_path() / ".agents":
        detail += " shared by Codex and GitHub Copilot"
    if conflicts:
        return ComponentResult(name, "SKIPPED", f"{detail}, preserved existing {', '.join(conflicts)}")
    return ComponentResult(name, "READY", detail)


def codex_bro_alias(cache_root: Path, checkout: PinnedCheckout | None) -> ComponentResult:
    """Codex resolves linked skills to pstack:<name>. Keep $bro directly invocable too."""
    profile = canonical_path(os.environ.get("CODEX_HOME") or home_path() / ".codex")
    alias = profile / "skills/bro"
    key = hashlib.sha256(os.fsencode(profile)).hexdigest()
    receipt = cache_root / "pstack-state" / f"bro-{key}.json"
    previous = load_json(receipt)
    files = ("agents/openai.yaml", "SKILL.md")
    if any(path.is_symlink() for path in (alias.parent, alias, alias / "agents")):
        raise SetupError("preserved symlinked Codex bro path")
    if not isinstance(previous, dict) or (previous and set(previous) != set(files)):
        raise SetupError("invalid Codex bro ownership receipt")
    if alias.exists() and not previous:
        return ComponentResult("Codex $bro", "SKIPPED", "preserved existing bro skill")
    for name in files:
        path = alias / name
        if path.is_symlink() or (path.exists() and (not path.is_file() or file_hash(path) != previous.get(name))):
            return ComponentResult("Codex $bro", "SKIPPED", "preserved customized bro skill")

    if not checkout:
        if previous:
            for name in reversed(files):
                (alias / name).unlink(missing_ok=True)
            for folder in (alias / "agents", alias):
                if folder.is_dir() and not any(folder.iterdir()):
                    folder.rmdir()
            receipt.unlink()
        return ComponentResult("Codex $bro", "READY", "no managed alias remains")

    source = checkout.path / "skills/bro"
    content = {name: (source / name).read_bytes() for name in files}
    hashes = {name: hashlib.sha256(data).hexdigest() for name, data in content.items()}
    (alias / "agents").mkdir(parents=True, exist_ok=True)
    for name, data in content.items():
        path = alias / name
        if not path.exists():
            with path.open("xb") as output:
                output.write(data)
        elif previous.get(name) != hashes[name]:
            if file_hash(path) != previous.get(name):
                raise SetupError("bro changed during setup")
            path.write_bytes(data)
    if hashes != previous:
        save_json(receipt, hashes)
    return ComponentResult("Codex $bro", "READY", "standalone alias with explicit invocation policy")


def setup_pstack(cache_root: Path, rollback: bool) -> list[ComponentResult]:
    checkout = None
    if not rollback:
        try:
            checkout = ensure_checkout(read_revision("pstack.lock"), cache_root / "pstack", PSTACK_UPSTREAM)
        except (OSError, SetupError) as exc:
            return [ComponentResult("pstack", "BLOCKED", str(exc))]
    results = []
    for profile, rule in (
        (home_path() / ".agents", "pstack-models.md"),
        (settings_path(home_path()).parent, "rules/pstack-models.md"),
    ):
        try:
            results.append(pstack_profile(profile, profile / rule, cache_root, checkout))
        except (OSError, SetupError) as exc:
            results.append(ComponentResult(f"pstack in {profile}", "BLOCKED", str(exc)))
    try:
        results.append(codex_bro_alias(cache_root, checkout))
    except (OSError, SetupError) as exc:
        results.append(ComponentResult("Codex $bro", "BLOCKED", str(exc)))
    return results


def print_results(results: list[ComponentResult]) -> None:
    print("Work-JATT agent workflow setup")
    for result in results:
        print(f"{result.name}: {result.state} - {result.detail}")
        if result.state in {"BLOCKED", "SKIPPED"}:
            print(f"  Repair: {result.repair}")
    print("T3 Labs: enable Settings > Labs > Workflows if the T3 UI does not list Luna Factory.")


def main() -> int:
    cache_root = home_path() / ".cache/work-jatt"
    cache_root.mkdir(parents=True, exist_ok=True)
    lock_path = cache_root / "ensure-agent-workflows.lock"
    with lock_path.open("a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        args = sys.argv[1:]
        binding = len(args) == 2 and args[0] == "--bind-legacy-profile" and args[1] in {"codex", "claude"}
        if args and args != ["--rollback"] and not binding:
            print(f"Usage: {Path(sys.argv[0]).name} [--rollback | --bind-legacy-profile codex|claude]")
            return 2
        try:
            legacy = legacy_provider_receipts(cache_root, args[1] if binding else None)
        except (OSError, SetupError) as exc:
            legacy = [ComponentResult("Legacy provider receipts", "BLOCKED", str(exc))]
        if binding:
            print_results(legacy)
            return 0
        rollback = args == ["--rollback"]
        # User registrations do not depend on a mounted Josh Room or a successful plugin fetch.
        providers = [configure_tester(cli, cache_root, rollback) for cli in ("codex", "claude", "copilot")]
        providers.extend(setup_pstack(cache_root, rollback))
        if rollback:
            print_results([
                *legacy,
                *providers,
                rollback_provider("Codex", cache_root),
                rollback_provider("Claude Code", cache_root),
                rollback_workflows(cache_root),
            ])
            return 0
        try:
            revision = read_revision()
            checkout = ensure_checkout(revision, cache_root / "plugins")
        except (OSError, SetupError) as exc:
            detail = str(exc)
            print_results(
                [
                    *providers,
                    ComponentResult("Pinned source", "BLOCKED", detail),
                    ComponentResult("Codex", "BLOCKED", "pinned source is unavailable"),
                    ComponentResult("Claude Code", "BLOCKED", "pinned source is unavailable"),
                    ComponentResult("T3 Workflows", "BLOCKED", "pinned source is unavailable"),
                ]
            )
            return 0

        results = [
            *legacy,
            *providers,
            ComponentResult("Pinned source", "READY", f"{revision} at {checkout.path}"),
            ensure_codex(checkout, cache_root),
            ensure_claude(checkout, cache_root),
            *setup_workflows(checkout, cache_root),
        ]
        print_results(results)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
