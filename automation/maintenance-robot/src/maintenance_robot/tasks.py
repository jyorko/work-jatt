"""RCC task entry points for the Work-JATT maintenance robot.

`robocorp.tasks` auto-logs project code (calls, arguments, locals) into
`output/log.html`. Actions Robot Utils reports progress through the same log.
"""

from __future__ import annotations

from html import escape
import json
import os
from pathlib import Path

from actions.robot_utils import ProgressTracker, RobotLog, runtime_logging
from robocorp import log
from robocorp.tasks import get_output_dir, task

from maintenance_robot.common import PhaseResult
from maintenance_robot.report import PHASES, render_pr_body, run_phases, to_report

ROBOT_ROOT = Path(os.environ.get("ROBOT_ROOT") or Path(__file__).resolve().parents[2]).resolve()
REPO_ROOT = ROBOT_ROOT.parents[1]

# robocorp.log redacts only names containing "password" or "passwd" by default.
SENSITIVE_NAMES = ("token", "authorization", "secret")
TOKEN_VARIABLES = ("GITHUB_TOKEN", "GH_TOKEN")


def _protect_secrets() -> None:
    """Redact credentials from log.html and the console before any phase runs."""
    for name in SENSITIVE_NAMES:
        log.add_sensitive_variable_name(name)
    for variable in TOKEN_VARIABLES:
        value = os.environ.get(variable)
        if value:
            log.hide_from_output(value)


def _output_dir() -> Path:
    output = Path(get_output_dir() or os.environ.get("ROBOT_ARTIFACTS") or ROBOT_ROOT / "output").resolve()
    output.mkdir(parents=True, exist_ok=True)
    return output


def _state(result: PhaseResult) -> str:
    return "failed" if result.errors else "updated" if result.updated else "no change"


def _summary_html(results: list[PhaseResult]) -> str:
    rows = []
    for result in results:
        state = _state(result)
        details = [f"{change['item']}: {change['before']} → {change['after']}" for change in result.changes]
        if result.updated:
            details.extend(result.notes)
        changes = "<br>".join(map(escape, details)) or "&mdash;"
        rows.append(f"<tr><td>{escape(result.title)}</td><td>{state}</td><td>{changes}</td></tr>")
    return (
        "<table><thead><tr><th>Phase</th><th>State</th><th>Changes</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>"
    )


@task
def maintenance() -> None:
    """Run every allowlisted update phase, then write the report and PR body."""
    _protect_secrets()
    logger = RobotLog()
    progress = ProgressTracker("Maintenance", len(PHASES), emit=logger.info)

    def report_phase(number: int, result: PhaseResult) -> None:
        progress.update(number, f"{result.title}: {_state(result)}")
        for change in result.changes:
            logger.info("  %s: %s -> %s", change["item"], change["before"], change["after"])
        if result.updated:
            for note in result.notes:
                logger.info("  %s", note)
        for warning in result.warnings:
            logger.warning("%s: %s", result.title, warning)
        for error in result.errors:
            logger.error("%s: %s", result.title, error)

    with runtime_logging():
        results = run_phases(REPO_ROOT, ROBOT_ROOT / "allowlists", on_result=report_phase)
    output = _output_dir()
    (output / "maintenance_report.json").write_text(json.dumps(to_report(results), indent=2) + "\n", encoding="utf-8")
    (output / "maintenance_pr_body.md").write_text(render_pr_body(results), encoding="utf-8")
    log.html(_summary_html(results))

    failures = [f"{result.title}: {error}" for result in results for error in result.errors]
    if failures:
        # Successful phases keep their edits; the workflow still proposes them and then fails the run.
        raise RuntimeError("; ".join(failures))
