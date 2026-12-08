"""Pin the newest stable Josh Room standalone VSIX release in `.devcontainer/josh-room.env`.

The release's `SHA256SUMS` supplies the checksum. Before the pin changes, the
devcontainer's own staging script downloads the VSIX and verifies it against
that checksum, exactly as container start-up will.
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Any

from maintenance_robot.common import SHA256, GitHub, MaintenanceError, PhaseResult, Runner, load_allowlist, repo_relative, semver
from maintenance_robot.env_files import read_env, write_env

ALLOWLIST = "josh_room.json"
STAGE_ENV = {
    "PATH", "HOME", "LANG", "LC_ALL", "TMPDIR",
    "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "NO_PROXY", "no_proxy",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "CURL_CA_BUNDLE",
}
TAG = re.compile(r"v(?P<version>\d+\.\d+\.\d+)-standalone-vsix")


def latest_release(github: GitHub, repo: str) -> tuple[str, dict[str, Any]]:
    candidates = []
    for release in github.stable_releases(repo):
        match = TAG.fullmatch(str(release.get("tag_name", "")))
        if match:
            candidates.append((semver(match["version"]), match["version"], release))
    if not candidates:
        raise MaintenanceError(f"{repo} has no stable vX.Y.Z-standalone-vsix release")
    _, version, release = max(candidates, key=lambda item: item[0])
    return version, release


def release_checksum(github: GitHub, release: dict[str, Any], version: str) -> str:
    asset_name = f"josh-room-{version}.vsix"
    assets = {item.get("name"): item for item in release.get("assets", []) if isinstance(item, dict)}
    if asset_name not in assets or "SHA256SUMS" not in assets:
        raise MaintenanceError(f"release {release.get('tag_name')} lacks {asset_name} or SHA256SUMS")
    sums = github.text(assets["SHA256SUMS"]["browser_download_url"])
    digests = [line.split()[0] for line in sums.splitlines() if line.split()[1:] == [asset_name]]
    if len(digests) != 1 or not SHA256.fullmatch(digests[0]):
        raise MaintenanceError(f"SHA256SUMS has no single checksum for {asset_name}")
    published = str(assets[asset_name].get("digest") or "")
    if published and published != f"sha256:{digests[0]}":
        raise MaintenanceError(f"SHA256SUMS disagrees with GitHub's digest for {asset_name}")
    return digests[0]


def stage(repo_root: Path, stage_script: str, version: str, digest: str, runner: Runner) -> None:
    with tempfile.TemporaryDirectory(prefix="work-jatt-josh-room-") as temporary:
        pin = Path(temporary) / "josh-room.env"
        pin.write_text(f'VERSION="{version}"\nEXPECTED_SHA256="{digest}"\n', encoding="utf-8")
        # Pass only what curl and the script need, so tokens and unrelated credentials stay out of the child and the log.
        env = {key: value for key, value in os.environ.items() if key in STAGE_ENV}
        env.update(JOSH_ROOM_PIN_FILE=str(pin), JOSH_ROOM_CACHE_DIR=str(Path(temporary) / "cache"))
        try:
            result = runner(["bash", str(repo_root / stage_script)], env=env, cwd=repo_root,
                            capture_output=True, text=True, check=False, timeout=600)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise MaintenanceError("Josh Room staging could not run") from exc
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip().splitlines()[-1:] or ["no output"]
            raise MaintenanceError(f"Josh Room {version} failed staging: {detail[0]}")


def update(repo_root: Path, allowlists: Path, *, github: GitHub | None = None,
           runner: Runner = subprocess.run) -> PhaseResult:
    result = PhaseResult("josh_room", "Josh Room VSIX")
    config = load_allowlist(allowlists / ALLOWLIST, {"repo", "pin_file", "stage_script"})
    pin_relative = repo_relative(config["pin_file"], "pin_file")
    stage_script = repo_relative(config["stage_script"], "stage_script")
    github = github or GitHub()
    pin_file = repo_root / pin_relative
    current = read_env(pin_file)
    current_version = current.get("VERSION", "")
    if semver(current_version) is None or not SHA256.fullmatch(current.get("EXPECTED_SHA256", "")):
        raise MaintenanceError(f"{pin_relative} must define VERSION=X.Y.Z and a 64-character EXPECTED_SHA256")

    version, release = latest_release(github, config["repo"])
    if semver(version) <= semver(current_version):
        result.notes.append(f"already at the latest stable release ({current_version})")
        return result
    digest = release_checksum(github, release, version)
    stage(repo_root, stage_script, version, digest, runner)
    write_env(pin_file, {"VERSION": version, "EXPECTED_SHA256": digest})
    result.touched(pin_relative)
    result.change("VSIX", current_version, version, str(release.get("html_url", "")))
    result.notes.append("the VSIX was downloaded and verified by `stage-josh-room.sh` against the release SHA256SUMS")
    return result
