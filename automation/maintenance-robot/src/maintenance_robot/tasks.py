"""RCC task entry points for the Work-JATT maintenance robot.

`robocorp.tasks` auto-logs project code (calls, arguments, locals) into
`output/log.html`; `pyproject.toml` excludes the GitHub client. `robocorp.log`
messages (`info`, `warn`, `critical`, `html`) go to `log.html` only, while
`console_message` also prints to the RCC console.
"""

from __future__ import annotations

from html import escape
import json
import os
from pathlib import Path

from robocorp import log
from robocorp.tasks import get_output_dir, task

from maintenance_robot.common import PhaseResult
from maintenance_robot.report import render_pr_body, run_phases, to_report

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


def _console(message: str, kind: str = log.ConsoleMessageKind.REGULAR) -> None:
    log.console_message(f"{message}\n", kind)


def _summary_html(results: list[PhaseResult]) -> str:
    rows = []
    for result in results:
        state = "failed" if result.errors else "updated" if result.updated else "no change"
        changes = "<br>".join(
            escape(f"{change['item']}: {change['before']} → {change['after']}") for change in result.changes
        ) or "&mdash;"
        rows.append(f"<tr><td>{escape(result.title)}</td><td>{state}</td><td>{changes}</td></tr>")
    return (
        "<table><thead><tr><th>Phase</th><th>State</th><th>Changes</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>"
    )


@task
def maintenance() -> None:
    """Run every allowlisted update phase, then write the report and PR body."""
    _protect_secrets()
    results = run_phases(REPO_ROOT, ROBOT_ROOT / "allowlists")
    output = _output_dir()
    (output / "maintenance_report.json").write_text(json.dumps(to_report(results), indent=2) + "\n", encoding="utf-8")
    (output / "maintenance_pr_body.md").write_text(render_pr_body(results), encoding="utf-8")
    log.html(_summary_html(results))

    for result in results:
        state = "failed" if result.errors else "updated" if result.updated else "no change"
        _console(f"{result.title}: {state}", log.ConsoleMessageKind.IMPORTANT if result.updated else log.ConsoleMessageKind.REGULAR)
        for change in result.changes:
            log.info(f"{result.title}: {change['item']} {change['before']} -> {change['after']}")
            _console(f"  {change['item']}: {change['before']} -> {change['after']}")
        for warning in result.warnings:
            log.warn(f"{result.title}: {warning}")
            _console(f"  warning: {warning}")
    failures = [f"{result.title}: {error}" for result in results for error in result.errors]
    for failure in failures:
        log.critical(failure)
        _console(failure, log.ConsoleMessageKind.ERROR)
    if failures:
        # Successful phases keep their edits; the workflow still proposes them and then fails the run.
        raise RuntimeError("; ".join(failures))
