"""Keep the robot's uv provider tool-lock on the newest stable uv release.

RCC owns lock creation: `rcc holotree uv-lock` checks the official release tag
and SHA-256 metadata over verified TLS and hashes the extracted executable. It
runs with a throwaway ROBOCORP_HOME so it cannot contend with the RCC run that
hosts this robot. The workflow then rebuilds the robot with the new lock
before any PR opens.

A lock names one target, so this robot builds on Linux x86_64 only; see
https://github.com/joshyorko/rcc/issues/320 for portable uv pinning.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from maintenance_robot.common import SHA256, GitHub, MaintenanceError, PhaseResult, Runner, load_allowlist, repo_relative, semver

ALLOWLIST = "uv_tool.json"
LOCK_BLOCK = re.compile(
    r"^(?P<indent>[ \t]+)tool-lock:\n"
    r"(?P=indent)[ \t]+version: (?P<version>\S+)\n"
    r"(?P=indent)[ \t]+target: (?P<target>\S+)\n"
    r"(?P=indent)[ \t]+archiveSHA256: (?P<archive>\S+)\n"
    r"(?P=indent)[ \t]+binarySHA256: (?P<binary>\S+)\n",
    re.M,
)


def read_lock(text: str, label: str) -> re.Match[str]:
    matches = list(LOCK_BLOCK.finditer(text))
    if len(matches) != 1:
        raise MaintenanceError(f"{label} must contain exactly one tool-lock block")
    return matches[0]


def render_lock(match: re.Match[str], lock: dict[str, str]) -> str:
    indent = match["indent"]
    inner = indent + "  "
    return (
        f"{indent}tool-lock:\n"
        f"{inner}version: {lock['version']}\n"
        f"{inner}target: {lock['target']}\n"
        f"{inner}archiveSHA256: {lock['archiveSHA256']}\n"
        f"{inner}binarySHA256: {lock['binarySHA256']}\n"
    )


def create_lock(version: str, runner: Runner) -> dict[str, str]:
    rcc = shutil.which("rcc")
    if not rcc:
        raise MaintenanceError("rcc is not on PATH; cannot create a verified uv tool lock")
    with tempfile.TemporaryDirectory(prefix="work-jatt-uv-lock-") as temporary:
        output = Path(temporary) / "uv-lock.json"
        env = dict(os.environ, ROBOCORP_HOME=str(Path(temporary) / "home"))
        try:
            result = runner([rcc, "--silent", "holotree", "uv-lock", "--version", version, "--output", str(output)],
                            env=env, capture_output=True, text=True, check=False, timeout=600)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise MaintenanceError("rcc holotree uv-lock could not run") from exc
        if result.returncode != 0 or not output.is_file():
            detail = (result.stderr or result.stdout).strip().splitlines()[-1:] or ["no output"]
            raise MaintenanceError(f"rcc holotree uv-lock {version} failed: {detail[0]}")
        try:
            lock = json.loads(output.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise MaintenanceError("rcc holotree uv-lock wrote invalid JSON") from exc
    if (
        not isinstance(lock, dict)
        or set(lock) != {"version", "target", "archiveSHA256", "binarySHA256"}
        or lock["version"] != version
        or not all(SHA256.fullmatch(str(lock[key])) for key in ("archiveSHA256", "binarySHA256"))
    ):
        raise MaintenanceError(f"rcc holotree uv-lock returned an unexpected lock for {version}")
    return {key: str(value) for key, value in lock.items()}


def update(repo_root: Path, allowlists: Path, *, github: GitHub | None = None,
           runner: Runner = subprocess.run) -> PhaseResult:
    result = PhaseResult("uv_tool", "uv provider tool")
    config = load_allowlist(allowlists / ALLOWLIST, {"repo", "max_major", "conda_file"})
    relative = repo_relative(config["conda_file"], "conda_file")
    max_major = config["max_major"]
    if max_major is not None and not isinstance(max_major, int):
        raise MaintenanceError(f"{ALLOWLIST} max_major must be an integer or null (no cap)")
    path = repo_root / relative
    text = path.read_text(encoding="utf-8")
    match = read_lock(text, relative)
    current = match["version"]
    if semver(current) is None:
        raise MaintenanceError(f"{relative} tool-lock version {current!r} is not X.Y.Z")

    candidates = []
    for release in (github or GitHub()).stable_releases(config["repo"]):
        tag = str(release.get("tag_name", ""))
        version = semver(tag)
        if version is not None and (max_major is None or version[0] <= max_major):
            candidates.append((version, tag.removeprefix("v"), release))
    if not candidates:
        raise MaintenanceError(f"{config['repo']} has no stable release")
    version, latest, release = max(candidates, key=lambda item: item[0])
    if version <= semver(current):
        result.notes.append(f"already at the latest uv release ({current})")
        return result

    lock = create_lock(latest, runner)
    if lock["target"] != match["target"]:
        raise MaintenanceError(f"uv lock target {lock['target']} does not match {match['target']} in {relative}")
    path.write_text(text[:match.start()] + render_lock(match, lock) + text[match.end():], encoding="utf-8")
    result.touched(relative)
    result.change("uv tool-lock", current, latest, str(release.get("html_url", "")))
    result.notes.append("lock created and verified by `rcc holotree uv-lock`")
    return result
