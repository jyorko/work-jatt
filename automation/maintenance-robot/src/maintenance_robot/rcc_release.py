"""Keep `rcc.env` on the newest stable RCC release (optionally capped at a major version).

The checksum is GitHub's SHA-256 digest for the release asset. The workflow
then installs that binary through `.github/actions/setup-rcc`, which verifies
the checksum and exact version, and rebuilds this robot before any PR opens.
"""

from __future__ import annotations

from pathlib import Path

from maintenance_robot.common import SHA256, GitHub, MaintenanceError, PhaseResult, load_allowlist, repo_relative, semver
from maintenance_robot.env_files import read_env, write_env

ALLOWLIST = "rcc.json"


def update(repo_root: Path, allowlists: Path, *, github: GitHub | None = None) -> PhaseResult:
    result = PhaseResult("rcc", "RCC release")
    config = load_allowlist(allowlists / ALLOWLIST, {"repo", "asset", "max_major", "pin_file"})
    pin_relative = repo_relative(config["pin_file"], "pin_file")
    max_major = config["max_major"]
    if max_major is not None and not isinstance(max_major, int):
        raise MaintenanceError(f"{ALLOWLIST} max_major must be an integer or null (no cap)")
    github = github or GitHub()
    pin_file = repo_root / pin_relative
    current = read_env(pin_file)
    current_version = current.get("RCC_VERSION", "")
    if semver(current_version) is None or not SHA256.fullmatch(current.get("RCC_LINUX64_SHA256", "")):
        raise MaintenanceError(f"{pin_relative} must define RCC_VERSION=X.Y.Z and RCC_LINUX64_SHA256")

    candidates = []
    newer_majors = set()
    for release in github.stable_releases(config["repo"]):
        tag = str(release.get("tag_name", ""))
        version = semver(tag)
        if version is None or not tag.startswith("v"):
            continue
        if max_major is not None and version[0] > max_major:
            newer_majors.add(tag)
            continue
        candidates.append((version, tag, release))
    if newer_majors:
        result.notes.append(f"newer major release(s) above max_major {max_major}: {', '.join(sorted(newer_majors))}")
    if not candidates:
        raise MaintenanceError(f"{config['repo']} has no stable release" + (f" within major {max_major}" if max_major is not None else ""))
    version, tag, release = max(candidates, key=lambda item: item[0])
    if version <= semver(current_version):
        result.notes.append(f"already at the latest allowed release ({current_version})")
        return result

    asset = next((item for item in release.get("assets", []) if item.get("name") == config["asset"]), None)
    digest = str((asset or {}).get("digest") or "")
    if not digest.startswith("sha256:") or not SHA256.fullmatch(digest.removeprefix("sha256:")):
        raise MaintenanceError(f"{tag} has no SHA-256 digest for {config['asset']}")
    new_version = tag.removeprefix("v")
    write_env(pin_file, {"RCC_VERSION": new_version, "RCC_LINUX64_SHA256": digest.removeprefix("sha256:")})
    result.touched(pin_relative)
    result.change("rcc", current_version, new_version, str(release.get("html_url", "")))
    return result
