"""Shared phase results, GitHub access, and allowlist helpers.

HTTP goes through `curl` and refs through `git ls-remote`, matching the
devcontainer scripts, so the robot inherits the host's CA and proxy setup.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any, Callable

SHA = re.compile(r"[0-9a-f]{40}")
SHA256 = re.compile(r"[0-9a-f]{64}")
SEMVER = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")
API = "https://api.github.com"

Runner = Callable[..., subprocess.CompletedProcess]


class MaintenanceError(RuntimeError):
    pass


@dataclass
class PhaseResult:
    """One maintenance phase: what moved, what was left alone, and why."""

    name: str
    title: str
    changes: list[dict[str, str]] = field(default_factory=list)
    changed_files: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def updated(self) -> bool:
        return bool(self.changed_files)

    def change(self, item: str, before: str, after: str, link: str = "") -> None:
        self.changes.append({"item": item, "before": before, "after": after, "link": link})

    def touched(self, relative: str) -> None:
        if relative not in self.changed_files:
            self.changed_files.append(relative)

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "updated": self.updated}


def load_allowlist(path: Path, keys: set[str]) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise MaintenanceError(f"could not read {path.name}") from exc
    if not isinstance(data, dict) or set(data) != keys:
        raise MaintenanceError(f"{path.name} must contain exactly: {', '.join(sorted(keys))}")
    return data


def repo_relative(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value or Path(value).is_absolute() or ".." in Path(value).parts:
        raise MaintenanceError(f"{label} must be a repository-relative path")
    return value


def semver(tag: str) -> tuple[int, int, int] | None:
    match = SEMVER.fullmatch(tag)
    return tuple(int(part) for part in match.groups()) if match else None  # type: ignore[return-value]


class GitHub:
    """Minimal read-only GitHub client. A token, when present, is sent on stdin, never argv."""

    def __init__(self, runner: Runner = subprocess.run, token: str | None = None):
        self.runner = runner
        self.token = token

    @staticmethod
    def _gh_cli_token() -> str:
        """Use the GitHub CLI's saved login when no token environment variable is set."""
        gh = shutil.which("gh")
        if not gh:
            return ""
        try:
            result = subprocess.run(
                [gh, "auth", "token", "--hostname", "github.com"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )
        except (OSError, subprocess.TimeoutExpired):
            return ""
        return result.stdout.strip() if result.returncode == 0 else ""

    def _curl(self, url: str, headers: list[str], timeout: int) -> str:
        args = [
            "curl", "--fail", "--location", "--silent", "--show-error",
            "--retry", "3", "--retry-all-errors", "--connect-timeout", "20", "--max-time", str(timeout),
            "--header", "User-Agent: work-jatt-maintenance-robot",
        ]
        for header in headers:
            args += ["--header", header]
        stdin = ""
        if url.startswith(API + "/"):
            if self.token is None:
                self.token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or self._gh_cli_token()
            if self.token:
                args += ["--header", "@-"]
                stdin = f"Authorization: Bearer {self.token}\n"
        args.append(url)
        try:
            result = self.runner(args, input=stdin, capture_output=True, text=True, check=False, timeout=timeout + 30)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise MaintenanceError(f"could not fetch {url}") from exc
        if result.returncode != 0:
            raise MaintenanceError(f"fetching {url} failed with curl status {result.returncode}")
        return result.stdout

    def api(self, path: str) -> Any:
        text = self._curl(
            f"{API}{path}",
            ["Accept: application/vnd.github+json", "X-GitHub-Api-Version: 2022-11-28"],
            timeout=60,
        )
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise MaintenanceError(f"GitHub API {path} returned invalid JSON") from exc

    def text(self, url: str) -> str:
        return self._curl(url, [], timeout=120)

    def stable_releases(self, repo: str, max_pages: int = 5) -> list[dict[str, Any]]:
        """Published, non-prerelease releases, newest first, across up to `max_pages` pages."""
        releases: list[dict[str, Any]] = []
        for page in range(1, max_pages + 1):
            batch = self.api(f"/repos/{repo}/releases?per_page=100&page={page}")
            if not isinstance(batch, list):
                raise MaintenanceError(f"{repo} releases have an unexpected shape")
            releases += [item for item in batch if isinstance(item, dict)]
            if len(batch) < 100:
                break
        return [item for item in releases if not item.get("draft") and not item.get("prerelease")]

    def tag_commit(self, repo: str, tag: str) -> str:
        """Resolve a tag to its commit, preferring the peeled object of annotated tags."""
        url = f"https://github.com/{repo}.git"
        try:
            result = self.runner(
                ["git", "ls-remote", "--tags", url, f"refs/tags/{tag}", f"refs/tags/{tag}^{{}}"],
                capture_output=True, text=True, check=False, timeout=60,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise MaintenanceError(f"could not query {url}") from exc
        if result.returncode != 0:
            raise MaintenanceError(f"git ls-remote failed for {repo} {tag} (status {result.returncode})")
        refs = dict(reversed(line.split()) for line in result.stdout.splitlines() if line.strip())
        commit = refs.get(f"refs/tags/{tag}^{{}}") or refs.get(f"refs/tags/{tag}")
        if not commit or not SHA.fullmatch(commit):
            raise MaintenanceError(f"{repo} has no tag {tag}")
        return commit
