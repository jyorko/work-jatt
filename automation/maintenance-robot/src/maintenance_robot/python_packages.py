"""Keep allowlisted `name==X.Y.Z` pins on the newest stable PyPI release.

`max_major` caps the major version, or `null` follows the newest release.
The uv provider tool is pinned by a tool-lock instead; see `uv_tool.py`.
"""

from __future__ import annotations

import json
from pathlib import Path
import re

from maintenance_robot.common import GitHub, MaintenanceError, PhaseResult, load_allowlist, repo_relative

ALLOWLIST = "python_packages.json"
STABLE = re.compile(r"\d+(?:\.\d+)*")


def _key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def pin_pattern(package: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![\w.-]){re.escape(package)}==(?P<version>[0-9][0-9A-Za-z.]*)")


def latest_version(client: GitHub, package: str, max_major: int | None) -> str:
    data = client.text(f"https://pypi.org/pypi/{package}/json")
    try:
        releases = json.loads(data)["releases"]
    except (ValueError, KeyError, TypeError) as exc:
        raise MaintenanceError(f"PyPI returned an unexpected answer for {package}") from exc
    versions = [
        version for version, files in releases.items()
        if STABLE.fullmatch(version) and (max_major is None or _key(version)[0] <= max_major)
        and files and not all(item.get("yanked") for item in files)
    ]
    if not versions:
        cap = f" within major {max_major}" if max_major is not None else ""
        raise MaintenanceError(f"PyPI has no stable {package} release{cap}")
    return max(versions, key=_key)


def _policy(package: str, policy: object) -> tuple[int | None, list]:
    if not isinstance(policy, dict) or set(policy) != {"max_major", "targets"} or not isinstance(policy["targets"], list):
        raise MaintenanceError(f"{ALLOWLIST} {package} needs exactly max_major and targets")
    max_major = policy["max_major"]
    if max_major is not None and not isinstance(max_major, int):
        raise MaintenanceError(f"{ALLOWLIST} {package} max_major must be an integer or null (no cap)")
    return max_major, policy["targets"]


def update(repo_root: Path, allowlists: Path, *, client: GitHub | None = None) -> PhaseResult:
    result = PhaseResult("python_packages", "Python packages")
    config = load_allowlist(allowlists / ALLOWLIST, {"packages"})
    client = client or GitHub()
    for package, policy in sorted(config["packages"].items()):
        max_major, targets = _policy(package, policy)
        latest = latest_version(client, package, max_major)
        pattern = pin_pattern(package)
        for target in targets:
            relative = repo_relative(target, f"{package} target")
            path = repo_root / relative
            text = path.read_text(encoding="utf-8")
            matches = list(pattern.finditer(text))
            if len(matches) != 1:
                raise MaintenanceError(f"{relative} must pin {package}== exactly once")
            current = matches[0]["version"]
            if STABLE.fullmatch(current) and _key(current) >= _key(latest):
                continue
            start, end = matches[0].span("version")
            path.write_text(text[:start] + latest + text[end:], encoding="utf-8")
            result.touched(relative)
            result.change(f"`{package}` in `{relative}`", current, latest,
                          f"https://pypi.org/project/{package}/{latest}/")
    if not result.changes:
        result.notes.append("all allowlisted packages already pin the newest allowed release")
    return result
