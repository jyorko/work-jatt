"""Run every maintenance phase in isolation and render one report and PR body."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from maintenance_robot import github_actions, josh_room, plugins_pin, python_packages, rcc_release
from maintenance_robot.common import MaintenanceError, PhaseResult

Phase = tuple[str, str, Callable[[Path, Path], PhaseResult]]

PHASES: tuple[Phase, ...] = (
    ("plugins_pin", "joshyorko/plugins pin", plugins_pin.update),
    ("pstack_pin", "backnotprop/pstack pin", plugins_pin.update_pstack),
    ("josh_room", "Josh Room VSIX", josh_room.update),
    ("rcc", "RCC release", rcc_release.update),
    ("github_actions", "GitHub Actions", github_actions.update),
    ("python_packages", "Python packages", python_packages.update),
)


def run_phases(repo_root: Path, allowlists: Path, phases: tuple[Phase, ...] = PHASES, *,
               on_result: Callable[[int, PhaseResult], None] | None = None) -> list[PhaseResult]:
    """A failing phase records its error and leaves its files untouched; later phases still run."""
    results = []
    for name, title, run in phases:
        try:
            result = run(repo_root, allowlists)
        except (MaintenanceError, OSError, ValueError, KeyError, TypeError) as exc:
            result = PhaseResult(name, title, errors=[str(exc) or type(exc).__name__])
        results.append(result)
        if on_result:
            on_result(len(results), result)
    return results


def to_report(results: list[PhaseResult]) -> dict:
    return {
        "updated": any(result.updated for result in results),
        "errors": sum(len(result.errors) for result in results),
        "phases": [result.to_dict() for result in results],
    }


def render_pr_body(results: list[PhaseResult]) -> str:
    updated = [result for result in results if result.changes]
    lines = ["## Automated maintenance", ""]
    if updated:
        lines += ["| Area | Item | Before | After |", "|---|---|---|---|"]
        for result in updated:
            for change in result.changes:
                after = f"[{change['after']}]({change['link']})" if change["link"] else change["after"]
                lines.append(f"| {result.title} | {change['item']} | `{change['before']}` | {after} |")
        lines.append("")
    else:
        lines += ["No pins changed.", ""]
    for result in results:
        details = [*result.notes, *(f"⚠️ {item}" for item in result.warnings), *(f"❌ {item}" for item in result.errors)]
        if result.changed_files:
            details.append("changed " + ", ".join(f"`{item}`" for item in result.changed_files))
        lines += [f"### {result.title}", "", *[f"- {item}" for item in details or ["no change"]], ""]
    lines += [
        "### Validation",
        "",
        "- Before this PR opened, the workflow installed RCC from the updated `rcc.env` and rebuilt and tested the "
        "maintenance robot from its updated `conda.yaml`.",
        "- After pulling the merged changes, run `bash .devcontainer/scripts/setup-provider-plugins.sh` or restart the "
        "devcontainer. Start new Codex, Claude Code or Copilot sessions to pick up updated skills and plugins.",
        "- Restart the devcontainer to stage Josh Room updates.",
    ]
    return "\n".join(lines) + "\n"
