"""Keep allowlisted `name==X.Y.Z` pins on the newest stable PyPI release.

`max_major` caps the major version, or `null` follows the newest release.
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
    return re.compile(
        rf"^(?P<prefix>[ \t]*-[ \t]+{re.escape(package)}==)(?P<version>[0-9][0-9A-Za-z.]*)"
        r"[ \t]*(?:#[ \t]*(?P<comment>[^\r\n]*))?(?=\r?$)",
        re.M,
    )


def latest_release(client: GitHub, package: str, max_major: int | None) -> tuple[str, str]:
    data = client.text(f"https://pypi.org/pypi/{package}/json")
    try:
        metadata = json.loads(data)
        releases = metadata["releases"]
        project = metadata.get("info", {}).get("name", package)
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
    return max(versions, key=_key), f"https://pypi.org/project/{project}"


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
        latest, link = latest_release(client, package, max_major)
        pattern = pin_pattern(package)
        for target in targets:
            relative = repo_relative(target, f"{package} target")
            path = repo_root / relative
            text = path.read_text(encoding="utf-8")
            matches = list(pattern.finditer(text))
            if len(matches) != 1:
                raise MaintenanceError(f"{relative} must pin {package}== exactly once")
            match = matches[0]
            current = match["version"]
            version = current if STABLE.fullmatch(current) and _key(current) >= _key(latest) else latest
            note = re.sub(r"^https?://pypi\.org/project/\S+\s*", "", match["comment"] or "")
            pin = match["prefix"] + version
            line = f"{pin} # {link}" + (f"  {note}" if note else "")
            if line == match[0]:
                continue
            path.write_text(text[:match.start()] + line + text[match.end():], encoding="utf-8")
            result.touched(relative)
            if current != version:
                result.change(f"`{package}` in `{relative}`", current, version, f"{link}/{version}/")
            else:
                result.notes.append(f"Refreshed the PyPI link for {package} in {relative}")
    if not result.updated:
        result.notes.append("all allowlisted packages already pin the newest allowed release")
    return result
