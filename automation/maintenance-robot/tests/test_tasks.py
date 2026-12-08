"""Logging and redaction checks for the RCC task module. Runs inside the robot's RCC environment."""

from __future__ import annotations

import os
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

try:
    from robocorp import log
    from maintenance_robot import tasks
except ImportError:  # Host Python without the robot environment.
    log = tasks = None

from maintenance_robot.common import PhaseResult  # noqa: E402


@unittest.skipIf(tasks is None, "robocorp-tasks/robocorp-log are installed only in the RCC environment")
class TaskLoggingTests(unittest.TestCase):
    def test_tokens_are_registered_for_redaction(self):
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "synthetic-token-value"}):
            tasks._protect_secrets()
        self.assertIn("synthetic-token-value", log.hide_strings_config().hide_strings)
        for name in ("token", "github_token", "authorization_header", "client_secret"):
            self.assertTrue(log.is_sensitive_variable_name(name), name)

    def test_summary_html_escapes_upstream_text(self):
        result = PhaseResult("rcc", "RCC <release>")
        result.touched("rcc.env")
        result.change("<script>", "1", "2")
        html = tasks._summary_html([result])
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("updated", html)


if __name__ == "__main__":
    unittest.main()
