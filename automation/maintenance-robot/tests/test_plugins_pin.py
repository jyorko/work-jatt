"""Synthetic checks for the marketplace and pstack pins."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import ANY, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from maintenance_robot import plugins_pin  # noqa: E402
from maintenance_robot.common import MaintenanceError  # noqa: E402

OLD = "1" * 40
NEW = "2" * 40
UPSTREAM = "https://github.com/joshyorko/plugins.git"


class FakeSetupError(RuntimeError):
    pass


class PluginsPinTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repo = Path(temporary.name) / "repo"
        self.allowlists = Path(temporary.name) / "allowlists"
        (self.repo / ".devcontainer").mkdir(parents=True)
        self.allowlists.mkdir()
        (self.repo / ".devcontainer/plugins.lock").write_text(f"{OLD}\n")
        (self.repo / "README.md").write_text(f"current reviewed pin is `{OLD}`; upstream PR merged at `{'3' * 40}`.\n")
        (self.allowlists / "plugins_pin.json").write_text(json.dumps(
            {"ref": "main", "lockfile": ".devcontainer/plugins.lock", "references": ["README.md"]}))
        self.setup = SimpleNamespace(UPSTREAM=UPSTREAM, SetupError=FakeSetupError, PLUGIN_RELATIVE_PATH=Path("plugins/rcc"))
        self.validated: list[str] = []

    def validate(self, setup, revision, cache_root):
        self.validated.append(revision)
        return {OLD: "0.6.1", NEW: "0.7.0"}[revision]

    def update(self, latest=NEW, validate=None):
        return plugins_pin.update(self.repo, self.allowlists, setup=self.setup,
                                  resolve=lambda upstream, ref: latest, validate=validate or self.validate)

    def test_advances_lock_and_only_the_old_pin_in_references(self):
        result = self.update()
        self.assertEqual((self.repo / ".devcontainer/plugins.lock").read_text(), f"{NEW}\n")
        readme = (self.repo / "README.md").read_text()
        self.assertIn(NEW, readme)
        self.assertNotIn(OLD, readme)
        self.assertIn("3" * 40, readme)
        self.assertEqual(result.changed_files, [".devcontainer/plugins.lock", "README.md"])
        self.assertEqual(result.changes[0]["link"], f"https://github.com/joshyorko/plugins/compare/{OLD}...{NEW}")
        self.assertIn("0.6.1 → 0.7.0", result.changes[0]["item"])
        self.assertEqual(self.validated, [NEW, OLD])

    def test_current_pin_is_a_noop_without_fetching(self):
        result = self.update(latest=OLD)
        self.assertFalse(result.updated)
        self.assertEqual(self.validated, [])

    def test_invalid_upstream_commit_raises_before_any_edit(self):
        def reject(setup, revision, cache_root):
            raise MaintenanceError(f"{revision} failed devcontainer validation: missing RCC")

        before = {path: path.read_text() for path in self.repo.rglob("*") if path.is_file()}
        with self.assertRaises(MaintenanceError):
            self.update(validate=reject)
        self.assertEqual(before, {path: path.read_text() for path in self.repo.rglob("*") if path.is_file()})

    def test_missing_v3_blocks_pin_and_documentation_updates(self):
        self.setup.ensure_checkout = Mock(return_value=SimpleNamespace(path=self.repo))
        self.setup.staged_luna_files = Mock(side_effect=FakeSetupError("missing luna-factory-v3@3"))
        before = {path: path.read_bytes() for path in self.repo.rglob("*") if path.is_file()}
        with self.assertRaisesRegex(MaintenanceError, "luna-factory-v3@3"):
            self.update(validate=plugins_pin.validate_revision)
        self.setup.ensure_checkout.assert_called_once_with(NEW, ANY)
        self.setup.staged_luna_files.assert_called_once_with(self.setup.ensure_checkout.return_value)
        self.assertEqual(before, {path: path.read_bytes() for path in before})

    def test_reference_without_pin_is_a_warning_not_an_edit(self):
        (self.repo / "README.md").write_text("no pin here\n")
        result = self.update()
        self.assertEqual(result.changed_files, [".devcontainer/plugins.lock"])
        self.assertTrue(result.warnings)

    def test_allowlist_rejects_paths_outside_the_repository(self):
        for value in ("/etc/passwd", "../outside"):
            (self.allowlists / "plugins_pin.json").write_text(
                json.dumps({"ref": "main", "lockfile": value, "references": []}))
            with self.subTest(value=value), self.assertRaises(MaintenanceError):
                self.update()


class PstackPinTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repo = Path(temporary.name)
        self.lock = self.repo / ".devcontainer/pstack.lock"
        self.lock.parent.mkdir()
        self.lock.write_text(f"{OLD}\n")
        self.allowlists = Path(__file__).resolve().parents[1] / "allowlists"
        self.setup = SimpleNamespace(PSTACK_UPSTREAM="https://github.com/backnotprop/pstack.git",
                                     SetupError=FakeSetupError, ensure_checkout=Mock())
        self.resolve = Mock(return_value=NEW)

    def update(self):
        return plugins_pin.update_pstack(self.repo, self.allowlists, setup=self.setup, resolve=self.resolve)

    def test_validates_pstack_and_reports_the_comparison(self):
        result = self.update()
        self.resolve.assert_called_once_with(self.setup.PSTACK_UPSTREAM, "main")
        self.setup.ensure_checkout.assert_called_once_with(NEW, ANY, self.setup.PSTACK_UPSTREAM)
        self.assertEqual(self.lock.read_text(), f"{NEW}\n")
        self.assertEqual(result.changed_files, [".devcontainer/pstack.lock"])
        self.assertEqual(result.changes[0]["link"], f"https://github.com/backnotprop/pstack/compare/{OLD}...{NEW}")

    def test_current_pin_skips_checkout(self):
        self.resolve.return_value = OLD
        self.assertFalse(self.update().updated)
        self.setup.ensure_checkout.assert_not_called()
        self.assertEqual(self.lock.read_text(), f"{OLD}\n")

    def test_rejected_checkout_preserves_pin(self):
        self.setup.ensure_checkout.side_effect = FakeSetupError("missing skill")
        with self.assertRaises(MaintenanceError):
            self.update()
        self.assertEqual(self.lock.read_text(), f"{OLD}\n")

    def test_invalid_pin_is_not_overwritten(self):
        self.lock.write_text("invalid\n")
        with self.assertRaises(MaintenanceError):
            self.update()
        self.assertEqual(self.lock.read_text(), "invalid\n")


class ResolveLatestTests(unittest.TestCase):
    def runner(self, returncode, stdout):
        return lambda args, **kwargs: subprocess.CompletedProcess(args, returncode, stdout, "")

    def test_parses_one_branch_head(self):
        self.assertEqual(plugins_pin.resolve_latest(UPSTREAM, "main", self.runner(0, f"{NEW}\trefs/heads/main\n")), NEW)

    def test_rejects_missing_or_ambiguous_answers(self):
        for returncode, stdout in ((2, ""), (0, ""), (0, f"{NEW}\trefs/heads/main\n{OLD}\trefs/heads/main\n")):
            with self.subTest(stdout=stdout), self.assertRaises(MaintenanceError):
                plugins_pin.resolve_latest(UPSTREAM, "main", self.runner(returncode, stdout))


if __name__ == "__main__":
    unittest.main()
