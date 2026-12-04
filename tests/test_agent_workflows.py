"""Scratch-home checks for the pinned provider plugin and T3 workflow setup."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / ".devcontainer/scripts/ensure-agent-workflows.py"
SPEC = importlib.util.spec_from_file_location("ensure_agent_workflows", SCRIPT)
assert SPEC and SPEC.loader
setup = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = setup
SPEC.loader.exec_module(setup)


class AgentWorkflowSetupTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.upstream = self.root / "upstream"
        self.checkout_path = self.root / "cache/plugins" / "327d96660f833379076565fe52e79cd6ccd87359"
        self.workflow_root = self.root / "t3/workflows"
        self.calls: list[tuple[str, ...]] = []
        self.codex_marketplaces: list[dict] = []
        self.codex_plugins: list[dict] = []
        self.claude_settings: dict = {}
        self.claude_known: dict = {}
        self._write_upstream()
        self.old_root = setup.ROOT
        setup.ROOT = self.root
        (self.root / ".devcontainer").mkdir()
        (self.root / ".devcontainer/plugins.lock").write_text(
            "327d96660f833379076565fe52e79cd6ccd87359\n"
        )
        self.env = {
            "HOME": str(self.home),
            "T3CODE_WORKFLOWS": str(self.workflow_root),
        }
        self.run_patch = patch.object(setup, "run", side_effect=self.fake_run)
        self.run_patch.start()
        self.addCleanup(self.run_patch.stop)
        self.which_patch = patch.object(
            setup.shutil,
            "which",
            side_effect=lambda name: f"/stub/{name}" if name in {"git", "codex", "claude", "bash"} else None,
        )
        self.which_patch.start()
        self.addCleanup(self.which_patch.stop)
        self.env_patch = patch.dict(os.environ, self.env, clear=True)
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)

    def tearDown(self):
        setup.ROOT = self.old_root

    def _write_upstream(self):
        for relative, value in {
            ".agents/plugins/marketplace.json": {
                "name": "plugins",
                "plugins": [{"name": "rcc", "source": {"path": "./plugins/rcc"}}],
            },
            ".claude-plugin/marketplace.json": {
                "name": "plugins",
                "plugins": [{"name": "rcc", "source": "./plugins/rcc"}],
            },
            "plugins/rcc/plugin.json": {"name": "rcc", "version": "0.6.1"},
        }.items():
            path = self.upstream / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(value))
        for skill in ("rcc-core", "action-server"):
            path = self.upstream / f"plugins/rcc/skills/{skill}/SKILL.md"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"# {skill}\n")
        installer = self.upstream / "plugins/luna-factory-t3/install.sh"
        installer.parent.mkdir(parents=True, exist_ok=True)
        installer.write_text("#!/bin/bash\n")
        for relative in setup.V2_FILES:
            path = self.upstream / "plugins/luna-factory-t3/workflows" / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"// {relative}\n")

    def fake_run(self, args, *, env=None, timeout=60, allow_failure=False):
        args = [str(value) for value in args]
        self.calls.append(tuple(args))
        if args[0] == "git":
            if "checkout" in args:
                destination = Path(args[2])
                shutil.copytree(self.upstream, destination, dirs_exist_ok=True)
                (destination / ".git").mkdir(exist_ok=True)
            if "config" in args:
                return subprocess.CompletedProcess(args, 0, setup.UPSTREAM + "\n", "")
            if "rev-parse" in args:
                return subprocess.CompletedProcess(args, 0, "327d96660f833379076565fe52e79cd6ccd87359\n", "")
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[0] == "bash":
            stage_root = Path(env["T3CODE_WORKFLOWS"])
            for relative in setup.V2_FILES:
                destination = stage_root / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(self.checkout_path / "plugins/luna-factory-t3/workflows" / relative, destination)
            return subprocess.CompletedProcess(args, 0, "Installed opt-in Luna Factory V2 at pinned revision\n", "")
        if args[0] == "systemctl":
            return subprocess.CompletedProcess(args, 1, "", "")
        if args[0] == "codex":
            if args[1:] == ["--version"]:
                return subprocess.CompletedProcess(args, 0, "codex-cli 0.174.0\n", "")
            if args[1:4] == ["plugin", "marketplace", "list"]:
                return self._json_result(args, {"marketplaces": self.codex_marketplaces})
            if args[1:3] == ["plugin", "list"]:
                return self._json_result(args, {"installed": self.codex_plugins, "available": []})
            if args[1:4] == ["plugin", "marketplace", "add"]:
                self.codex_marketplaces.append({"name": "plugins", "root": args[4]})
                return self._json_result(args, {"marketplaceName": "plugins"})
            if args[1:3] == ["plugin", "add"]:
                version = "0.6.1"
                plugin_root = str(self.checkout_path / "plugins/rcc")
                self.codex_plugins.append(
                    {
                        "pluginId": "rcc@plugins",
                        "name": "rcc",
                        "marketplaceName": "plugins",
                        "version": version,
                        "enabled": True,
                        "source": {"source": "local", "path": plugin_root},
                    }
                )
                cache = self.home / ".codex/plugins/cache/plugins/rcc" / version
                shutil.copytree(self.checkout_path / "plugins/rcc", cache, dirs_exist_ok=True)
                return self._json_result(args, {"pluginId": "rcc@plugins"})
            if args[1:3] == ["plugin", "remove"]:
                self.codex_plugins = [item for item in self.codex_plugins if item["pluginId"] != args[3]]
                return self._json_result(args, {"removed": args[3]})
            if args[1:4] == ["plugin", "marketplace", "remove"]:
                self.codex_marketplaces = []
                return self._json_result(args, {"removed": args[4]})
        if args[0] == "claude":
            if args[1:] == ["--version"]:
                return subprocess.CompletedProcess(args, 0, "2.0.0\n", "")
            if args[-1:] == ["--help"] and any(value in args for value in ("marketplace", "install", "uninstall")):
                return subprocess.CompletedProcess(args, 0, "--scope <user|project|local> user\n", "")
            if args[1:4] == ["plugin", "marketplace", "add"]:
                source = {"source": "directory", "path": args[4]}
                self.claude_settings.setdefault("extraKnownMarketplaces", {})["plugins"] = {"source": source}
                self.claude_known["plugins"] = {"source": source}
                self._save_claude_files()
                return subprocess.CompletedProcess(args, 0, "", "")
            if args[1:3] == ["plugin", "install"]:
                self.claude_settings.setdefault("enabledPlugins", {})["rcc@plugins"] = True
                self._save_claude_files()
                cache = self.home / ".claude/plugins/cache/plugins/rcc/0.6.1"
                shutil.copytree(self.checkout_path / "plugins/rcc", cache, dirs_exist_ok=True)
                return subprocess.CompletedProcess(args, 0, "", "")
            if args[1:3] == ["plugin", "uninstall"]:
                self.claude_settings.setdefault("enabledPlugins", {})["rcc@plugins"] = False
                self._save_claude_files()
                return subprocess.CompletedProcess(args, 0, "", "")
            if args[1:4] == ["plugin", "marketplace", "remove"]:
                self.claude_settings.get("extraKnownMarketplaces", {}).pop("plugins", None)
                self.claude_known.pop("plugins", None)
                self._save_claude_files()
                return subprocess.CompletedProcess(args, 0, "", "")
        raise AssertionError(f"unexpected command: {args}")

    def _json_result(self, args, value):
        return subprocess.CompletedProcess(args, 0, json.dumps(value), "")

    def _save_claude_files(self):
        settings = self.home / ".claude/settings.json"
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(json.dumps(self.claude_settings))
        known = self.home / ".claude/plugins/known_marketplaces.json"
        known.parent.mkdir(parents=True, exist_ok=True)
        known.write_text(json.dumps(self.claude_known))

    def _setup_checkout(self):
        cache = self.home / ".cache/work-jatt/plugins"
        checkout = setup.ensure_checkout("327d96660f833379076565fe52e79cd6ccd87359", cache)
        self.checkout_path = checkout.path
        return checkout

    def _run_components(self, checkout, state):
        return [
            setup.ensure_codex(checkout, state["codex"]),
            setup.ensure_claude(checkout, state["claude"]),
            setup.ensure_t3_v2(checkout, self.home / ".cache/work-jatt"),
        ]

    def test_reconcile_installs_only_rcc_and_restores_deleted_managed_workflow(self):
        checkout = self._setup_checkout()
        state = {"codex": {}, "claude": {}}
        first = self._run_components(checkout, state)
        self.assertEqual([item.state for item in first], ["READY", "READY", "REPAIRED"])
        self.assertEqual([item[3] for item in self.calls if item[:3] == ("codex", "plugin", "add")],
                         ["rcc@plugins"])
        self.assertTrue((self.home / ".codex/plugins/cache/plugins/rcc/0.6.1/skills/action-server/SKILL.md").is_file())
        self.assertTrue((self.home / ".claude/plugins/cache/plugins/rcc/0.6.1/skills/rcc-core/SKILL.md").is_file())
        self.assertFalse(any("tldr" in item or "bootstrapper" in item for call in self.calls for item in call))

        removed = self.workflow_root / "v2/convergence.ts"
        removed.unlink()
        before = len(self.calls)
        second = self._run_components(self._setup_checkout(), state)
        self.assertEqual([item.state for item in second], ["READY", "READY", "REPAIRED"])
        self.assertEqual(removed.read_text(), "// v2/convergence.ts\n")
        repair_calls = self.calls[before:]
        self.assertFalse(any(call[:4] == ("codex", "plugin", "marketplace", "add") for call in repair_calls))
        self.assertFalse(any(call[:3] == ("codex", "plugin", "add") for call in repair_calls))
        self.assertFalse(any(call[:4] == ("claude", "plugin", "install", "rcc@plugins")
                             for call in repair_calls))
        self.assertEqual(sum(call[0] == "git" and "fetch" in call for call in self.calls), 1)

    def test_conflicting_codex_marketplace_and_explicit_disables_are_preserved(self):
        self.codex_marketplaces = [{"name": "plugins", "root": str(self.root / "someone-elses-plugins")}]
        checkout = self._setup_checkout()
        result = setup.ensure_codex(checkout, {})
        self.assertEqual(result.state, "BLOCKED")
        self.assertFalse(any(call[:4] == ("codex", "plugin", "marketplace", "add") for call in self.calls))

        self.codex_marketplaces.clear()
        self.codex_plugins = [{
            "pluginId": "rcc@plugins",
            "name": "rcc",
            "enabled": False,
            "source": {"source": "local", "path": str(checkout.path / "plugins/rcc")},
        }]
        before = len(self.calls)
        result = setup.ensure_codex(checkout, {})
        self.assertEqual(result.state, "SKIPPED")
        self.assertFalse(any(call[:3] == ("codex", "plugin", "add") for call in self.calls[before:]))
        self.assertFalse(any(call[:4] == ("codex", "plugin", "marketplace", "add") for call in self.calls[before:]))

        self.claude_settings = {"enabledPlugins": {"rcc@plugins": False}}
        self._save_claude_files()
        before = len(self.calls)
        result = setup.ensure_claude(checkout, {})
        self.assertEqual(result.state, "SKIPPED")
        self.assertFalse(any(
            call[1:4] == ("plugin", "marketplace", "add")
            and len(call) > 4
            and call[4] != "--help"
            for call in self.calls[before:]
        ))

    def test_claude_rcc_conflict_is_detected_before_marketplace_write(self):
        checkout = self._setup_checkout()
        self.claude_settings = {"enabledPlugins": {"rcc@another-marketplace": True}}
        self._save_claude_files()
        before = len(self.calls)
        result = setup.ensure_claude(checkout, {})
        self.assertEqual(result.state, "BLOCKED")
        self.assertFalse(any(
            call[1:4] == ("plugin", "marketplace", "add")
            and len(call) > 4
            and call[4] != "--help"
            for call in self.calls[before:]
        ))

    def test_unowned_workflow_collision_is_not_overwritten(self):
        self.workflow_root.mkdir(parents=True)
        target = self.workflow_root / "luna-factory-v2.ts"
        target.write_text("user-owned workflow\n")
        checkout = self._setup_checkout()
        result = setup.ensure_t3_v2(checkout, self.home / ".cache/work-jatt")
        self.assertEqual(result.state, "BLOCKED")
        self.assertEqual(target.read_text(), "user-owned workflow\n")
        self.assertFalse((self.workflow_root / "v2/convergence.ts").exists())

    def test_rollback_removes_only_workflows_created_by_setup(self):
        checkout = self._setup_checkout()
        adopted = self.workflow_root / "luna-factory-v2.ts"
        adopted.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(checkout.path / "plugins/luna-factory-t3/workflows/luna-factory-v2.ts", adopted)
        result = setup.ensure_t3_v2(checkout, self.home / ".cache/work-jatt")
        self.assertEqual(result.state, "REPAIRED")

        result = setup.rollback_workflows(self.home / ".cache/work-jatt")
        self.assertEqual(result.state, "READY")
        self.assertTrue(adopted.is_file())
        self.assertFalse((self.workflow_root / "v2/convergence.ts").exists())
        self.assertFalse((self.workflow_root / "v2/proof.ts").exists())

    def test_claude_rollback_preserves_a_changed_marketplace_source(self):
        checkout = self._setup_checkout()
        changed_source = str(self.root / "user-plugins")
        self.claude_settings = {
            "extraKnownMarketplaces": {
                "plugins": {"source": {"source": "directory", "path": changed_source}}
            },
            "enabledPlugins": {"rcc@plugins": True},
        }
        self.claude_known = {
            "plugins": {"source": {"source": "directory", "path": changed_source}}
        }
        self._save_claude_files()
        state = {
            "schemaVersion": 1,
            "providers": {
                "claude": {
                    "marketplaceOwned": True,
                    "pluginOwned": True,
                    "marketplaceRoot": str(checkout.path),
                }
            },
        }
        result = setup.rollback_provider("Claude Code", state, self.home / ".cache/work-jatt")
        self.assertEqual(result.state, "BLOCKED")
        self.assertTrue(self.claude_settings["enabledPlugins"]["rcc@plugins"])
        self.assertFalse(any(call[:3] == ("claude", "plugin", "uninstall") for call in self.calls))

    def test_failed_pinned_fetch_reports_without_failing_container_entry(self):
        (self.home / ".cache/work-jatt").mkdir(parents=True)
        with patch.object(setup, "ROOT", self.root), patch.object(
            setup, "run", side_effect=setup.SetupError("git exited with status 128")
        ), patch.object(sys, "argv", [str(SCRIPT)]):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                status = setup.main()
        self.assertEqual(status, 0)
        self.assertIn("Pinned source: BLOCKED", output.getvalue())
        self.assertIn("T3 Workflows: BLOCKED", output.getvalue())


if __name__ == "__main__":
    unittest.main()
