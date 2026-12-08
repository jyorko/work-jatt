"""Pin allowlisted workflow `uses:` references to the newest release commit with a version comment."""

from __future__ import annotations

from pathlib import Path
import re

from maintenance_robot.common import GitHub, MaintenanceError, PhaseResult, load_allowlist, repo_relative, semver

ALLOWLIST = "github_actions.json"
USES = re.compile(
    r"^(?P<prefix>\s*(?:-\s+)?uses:\s*)"
    r"(?P<repo>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)(?P<path>/[^@\s]*)?"
    r"@(?P<ref>[^\s#]+)"
    r"(?:\s+#\s*(?P<comment>\S+).*)?$"
)


class ReleaseLookup:
    def __init__(self, github: GitHub, policies: dict[str, dict]):
        self.github = github
        self.policies = policies
        self.cache: dict[str, tuple[str, str, list[str]]] = {}

    def target(self, repo: str) -> tuple[str, str, list[str]]:
        """Return (tag, commit, newer majors above the cap) for an allowlisted action."""
        if repo not in self.cache:
            max_major = self.policies[repo]["max_major"]
            allowed, above = [], []
            for release in self.github.stable_releases(repo):
                tag = str(release.get("tag_name", ""))
                version = semver(tag)
                if version is None:
                    continue
                (allowed if version[0] <= max_major else above).append((version, tag))
            if not allowed:
                raise MaintenanceError(f"{repo} has no stable release within major {max_major}")
            _, tag = max(allowed)
            self.cache[repo] = (tag, self.github.tag_commit(repo, tag), [item[1] for item in sorted(above)])
        return self.cache[repo]


def update(repo_root: Path, allowlists: Path, *, github: GitHub | None = None) -> PhaseResult:
    result = PhaseResult("github_actions", "GitHub Actions")
    config = load_allowlist(allowlists / ALLOWLIST, {"workflows_dir", "actions"})
    workflows = repo_root / repo_relative(config["workflows_dir"], "workflows_dir")
    policies = config["actions"]
    if not isinstance(policies, dict) or any(
        not isinstance(policy, dict) or not isinstance(policy.get("max_major"), int) for policy in policies.values()
    ):
        raise MaintenanceError(f"{ALLOWLIST} actions must map owner/repo to {{\"max_major\": N}}")
    lookup = ReleaseLookup(github or GitHub(), policies)
    unlisted: set[str] = set()
    capped: dict[str, list[str]] = {}
    # Repository-local composite actions are scanned too: they pin third-party actions as well.
    files = sorted([*workflows.glob("*.yml"), *workflows.glob("*.yaml"),
                    *(repo_root / ".github/actions").glob("*/action.yml")])
    for path in files:
        relative = str(path.relative_to(repo_root))
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        changed = False
        for index, line in enumerate(lines):
            body = line.rstrip("\r\n")
            match = USES.match(body)
            if not match or match["repo"].startswith("."):
                continue
            repo = match["repo"]
            if repo not in policies:
                unlisted.add(repo)
                continue
            tag, commit, above = lookup.target(repo)
            if above:
                capped[repo] = above
            if match["ref"] == commit and match["comment"] == tag:
                continue
            before = match["comment"] or match["ref"]
            replacement = f"{match['prefix']}{repo}{match['path'] or ''}@{commit}  # {tag}"
            lines[index] = replacement + line[len(body):]
            result.change(f"`{repo}` in `{relative}`", before, tag, f"https://github.com/{repo}/releases/tag/{tag}")
            changed = True
        if changed:
            path.write_text("".join(lines), encoding="utf-8")
            result.touched(relative)
    for repo in sorted(unlisted):
        result.warnings.append(f"`{repo}` is not in {ALLOWLIST}; left unchanged")
    for repo, above in sorted(capped.items()):
        result.notes.append(f"`{repo}` has newer major release(s) above max_major: {', '.join(above)}")
    if not result.changes:
        result.notes.append("all allowlisted actions already pin the newest allowed release")
    return result
