"""Scratch-home checks for pinned provider plugins and Luna Factory V1."""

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
        self.cache = self.home / ".cache/work-jatt"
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
        sources = {
            "luna-factory.ts": "plugins/luna-factory-t3/workflows/luna-factory.ts",
            "luna-factory-policy/SKILL.md": "plugins/luna-factory/skills/luna-factory/SKILL.md",
            "luna-factory-policy/references/routing-and-evidence.md":
                "plugins/luna-factory/skills/luna-factory/references/routing-and-evidence.md",
            "user-skills/luna-factory-t3/SKILL.md":
                "plugins/luna-factory-t3/skills/luna-factory-t3/SKILL.md",
        }
        for relative, source in sources.items():
            path = self.upstream / source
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
            stage_home = Path(env["HOME"])
            sources = {
                "luna-factory.ts": "plugins/luna-factory-t3/workflows/luna-factory.ts",
                "luna-factory-policy/SKILL.md": "plugins/luna-factory/skills/luna-factory/SKILL.md",
                "luna-factory-policy/references/routing-and-evidence.md":
                    "plugins/luna-factory/skills/luna-factory/references/routing-and-evidence.md",
                "user-skills/luna-factory-t3/SKILL.md":
                    "plugins/luna-factory-t3/skills/luna-factory-t3/SKILL.md",
            }
            for relative, source in sources.items():
                destination = setup.workflow_destination(stage_root, stage_home, relative)
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(self.checkout_path / source, destination)
            return subprocess.CompletedProcess(args, 0, "Installed Luna Factory for T3 at pinned revision\n", "")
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
            if args[1:4] == ["plugin", "marketplace", "list"]:
                return self._json_result(args, [{"name": name} for name in self.claude_known])
            if args[1:3] == ["plugin", "list"]:
                return self._json_result(args, [{"id": name, "scope": "user"}
                                                for name in self.claude_settings.get("enabledPlugins", {})])
            if args[1:3] == ["plugin", "install"]:
                self.claude_settings.setdefault("enabledPlugins", {})["rcc@plugins"] = True
                self._save_claude_files()
                cache = self.home / ".claude/plugins/cache/plugins/rcc/0.6.1"
                shutil.copytree(self.checkout_path / "plugins/rcc", cache, dirs_exist_ok=True)
                return subprocess.CompletedProcess(args, 0, "", "")
            if args[1:3] == ["plugin", "uninstall"]:
                self.claude_settings.setdefault("enabledPlugins", {}).pop("rcc@plugins", None)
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

    def _run_components(self, checkout):
        return [
            setup.ensure_codex(checkout, self.cache),
            setup.ensure_claude(checkout, self.cache),
            setup.ensure_t3_v1(checkout, self.home / ".cache/work-jatt", self.workflow_root, self.home),
        ]

    def test_reconcile_installs_only_rcc_and_restores_deleted_managed_workflow(self):
        checkout = self._setup_checkout()
        first = self._run_components(checkout)
        self.assertEqual([item.state for item in first], ["READY", "READY", "REPAIRED"])
        self.assertEqual([item[3] for item in self.calls if item[:3] == ("codex", "plugin", "add")],
                         ["rcc@plugins"])
        self.assertTrue((self.home / ".codex/plugins/cache/plugins/rcc/0.6.1/skills/action-server/SKILL.md").is_file())
        self.assertTrue((self.home / ".claude/plugins/cache/plugins/rcc/0.6.1/skills/rcc-core/SKILL.md").is_file())
        self.assertFalse(any("tldr" in item or "bootstrapper" in item for call in self.calls for item in call))

        removed = self.workflow_root / "luna-factory-policy/SKILL.md"
        removed.unlink()
        before = len(self.calls)
        second = self._run_components(self._setup_checkout())
        self.assertEqual([item.state for item in second], ["READY", "READY", "REPAIRED"])
        self.assertEqual(removed.read_text(), "// luna-factory-policy/SKILL.md\n")
        repair_calls = self.calls[before:]
        self.assertFalse(any(call[:4] == ("codex", "plugin", "marketplace", "add") for call in repair_calls))
        self.assertFalse(any(call[:3] == ("codex", "plugin", "add") for call in repair_calls))
        self.assertFalse(any(call[:4] == ("claude", "plugin", "install", "rcc@plugins")
                             for call in repair_calls))
        self.assertEqual(sum(call[0] == "git" and "fetch" in call for call in self.calls), 1)

    def test_luna_factory_uses_the_pinned_default_v1_installer(self):
        checkout = self._setup_checkout()
        before = len(self.calls)
        staged = setup.staged_v1_files(checkout)
        installer_calls = [call for call in self.calls[before:] if call[0] == "bash"]
        self.assertEqual(len(installer_calls), 1)
        self.assertEqual(installer_calls[0][-1], checkout.revision)
        self.assertNotIn("--v2", installer_calls[0])
        self.assertEqual(set(staged), {str(path) for path in setup.LUNA_FILES})

    def test_repeat_start_is_noop_and_preserves_existing_v2_files(self):
        checkout = self._setup_checkout()
        v2_files = {
            self.workflow_root / "luna-factory-v2.ts": b"existing v2 workflow",
            self.workflow_root / "v2/convergence.ts": b"existing v2 helper",
            self.workflow_root / "v2/proof.ts": b"existing v2 helper",
        }
        for path, content in v2_files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)

        first = setup.ensure_t3_v1(checkout, self.cache, self.workflow_root, self.home)
        self.assertEqual(first.state, "REPAIRED")
        before = {
            str(relative): setup.workflow_destination(self.workflow_root, self.home, str(relative)).stat().st_mtime_ns
            for relative in setup.LUNA_FILES
        }
        second = setup.ensure_t3_v1(checkout, self.cache, self.workflow_root, self.home)
        self.assertEqual(second.state, "READY")
        self.assertEqual(before, {
            str(relative): setup.workflow_destination(self.workflow_root, self.home, str(relative)).stat().st_mtime_ns
            for relative in setup.LUNA_FILES
        })
        self.assertEqual({path: path.read_bytes() for path in v2_files}, v2_files)

    def test_setup_only_observes_t3_service_and_does_not_start_or_restart_it(self):
        checkout = self._setup_checkout()
        before = len(self.calls)
        results = setup.setup_workflows(checkout, self.cache)
        self.assertEqual([item.state for item in results], ["REPAIRED", "UNVERIFIED"])
        service_calls = [call for call in self.calls[before:] if call[0] == "systemctl"]
        self.assertTrue(any(call[1:] == ("--user", "show", "t3code.service", "--property=MainPID", "--value")
                            for call in service_calls))
        self.assertFalse(any(any(word in {"start", "restart", "stop", "install"} for word in call)
                             for call in service_calls))

    def test_lifecycle_hooks_run_provider_setup_after_provider_clis_are_available(self):
        repo = Path(__file__).resolve().parents[1]
        bootstrap = (repo / ".devcontainer/scripts/bootstrap-review.sh").read_text()
        runtime = (repo / ".devcontainer/scripts/ensure-review-runtime.sh").read_text()
        task = (repo / ".vscode/install-t3-service.sh").read_text()
        self.assertLess(bootstrap.index("run_script install-claude-code.sh"),
                        bootstrap.index("run_script setup-provider-plugins.sh"))
        self.assertLess(bootstrap.index("run_script setup-provider-plugins.sh"),
                        bootstrap.index("run_script install-review-package.sh"))
        self.assertLess(runtime.index("/install-claude-code.sh"),
                        runtime.index("/setup-provider-plugins.sh"))
        self.assertLess(task.index("/setup-provider-plugins.sh"),
                        task.index("service install"))

    def test_conflicting_codex_marketplace_and_explicit_disables_are_preserved(self):
        self.codex_marketplaces = [{"name": "plugins", "root": str(self.root / "someone-elses-plugins")}]
        checkout = self._setup_checkout()
        result = setup.ensure_codex(checkout, self.cache)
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
        result = setup.ensure_codex(checkout, self.cache)
        self.assertEqual(result.state, "SKIPPED")
        self.assertFalse(any(call[:3] == ("codex", "plugin", "add") for call in self.calls[before:]))
        self.assertFalse(any(call[:4] == ("codex", "plugin", "marketplace", "add") for call in self.calls[before:]))

        self.claude_settings = {"enabledPlugins": {"rcc@plugins": False}}
        self._save_claude_files()
        before = len(self.calls)
        result = setup.ensure_claude(checkout, self.cache)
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
        result = setup.ensure_claude(checkout, self.cache)
        self.assertEqual(result.state, "BLOCKED")
        self.assertFalse(any(
            call[1:4] == ("plugin", "marketplace", "add")
            and len(call) > 4
            and call[4] != "--help"
            for call in self.calls[before:]
        ))

    def test_unowned_workflow_collision_is_not_overwritten(self):
        self.workflow_root.mkdir(parents=True)
        target = self.workflow_root / "luna-factory.ts"
        target.write_text("user-owned workflow\n")
        checkout = self._setup_checkout()
        result = setup.ensure_t3_v1(checkout, self.home / ".cache/work-jatt")
        self.assertEqual(result.state, "BLOCKED")
        self.assertEqual(target.read_text(), "user-owned workflow\n")
        self.assertFalse((self.workflow_root / "luna-factory-policy/SKILL.md").exists())

    def test_rollback_removes_only_workflows_created_by_setup(self):
        checkout = self._setup_checkout()
        adopted = self.workflow_root / "luna-factory.ts"
        adopted.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(checkout.path / "plugins/luna-factory-t3/workflows/luna-factory.ts", adopted)
        result = setup.ensure_t3_v1(checkout, self.home / ".cache/work-jatt")
        self.assertEqual(result.state, "REPAIRED")

        result = setup.rollback_workflows(self.home / ".cache/work-jatt")
        self.assertEqual(result.state, "READY")
        self.assertTrue(adopted.is_file())
        self.assertFalse((self.workflow_root / "luna-factory-policy/SKILL.md").exists())
        self.assertFalse((self.workflow_root / "luna-factory-policy/references/routing-and-evidence.md").exists())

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
        receipt = setup.ProviderReceipt.load("claude", self.cache)
        receipt.record("marketplace", checkout.path)
        receipt.record("plugin", checkout.path)
        result = setup.rollback_provider("Claude Code", self.cache)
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

    def test_pin_change_preserves_adopted_file_and_previous_installation(self):
        checkout = self._setup_checkout()
        staged = setup.staged_v1_files(checkout)
        adopted_relative = str(setup.LUNA_FILES[0])
        adopted = setup.workflow_destination(self.workflow_root, self.home, adopted_relative)
        adopted.parent.mkdir(parents=True)
        adopted.write_bytes(staged[adopted_relative])
        setup.ensure_t3_v1(checkout, self.cache, self.workflow_root, self.home)
        originals = {
            relative: setup.workflow_destination(self.workflow_root, self.home, str(relative)).read_bytes()
            for relative in setup.LUNA_FILES
        }
        next_pin = {relative: b"next pin" for relative in staged}
        with patch.object(setup, "staged_v1_files", return_value=next_pin):
            self.assertEqual(setup.ensure_t3_v1(checkout, self.cache, self.workflow_root, self.home).state, "BLOCKED")
        self.assertEqual(originals, {
            relative: setup.workflow_destination(self.workflow_root, self.home, str(relative)).read_bytes()
            for relative in setup.LUNA_FILES
        })

    def test_interrupted_workflow_publish_keeps_ownership_on_retry_or_rollback(self):
        checkout = self._setup_checkout()
        publish = os.link
        for retry in (True, False):
            with self.subTest(retry=retry):
                def interrupt(src, dst):
                    if Path(dst).name == "SKILL.md":
                        raise OSError("simulated interruption after the first file")
                    publish(src, dst)
                with patch.object(setup.os, "link", side_effect=interrupt):
                    self.assertEqual(setup.ensure_t3_v1(checkout, self.cache).state, "BLOCKED")
                self.assertTrue(setup.workflow_destination(self.workflow_root, self.home, str(setup.LUNA_FILES[0])).exists())
                if retry:
                    self.assertEqual(setup.ensure_t3_v1(checkout, self.cache).state, "REPAIRED")
                self.assertEqual(setup.rollback_workflows(self.cache).state, "READY")
                self.assertFalse(any(setup.workflow_destination(self.workflow_root, self.home, str(p)).exists() for p in setup.LUNA_FILES))

    def test_rollback_preflights_workflow_directories(self):
        setup.ensure_t3_v1(self._setup_checkout(), self.cache)
        directory = self.workflow_root / "luna-factory-policy"
        directory.rename(self.root / "original")
        directory.symlink_to(self.root / "original", target_is_directory=True)
        self.assertEqual(setup.rollback_workflows(self.cache).state, "BLOCKED")
        self.assertTrue(all(setup.workflow_destination(self.workflow_root, self.home, str(p)).exists() for p in setup.LUNA_FILES))

    def test_provider_ownership_is_on_disk_before_installation(self):
        checkout = self._setup_checkout()
        def interrupt(args, **kwargs):
            result = self.fake_run(args, **kwargs)
            if args[:3] == ["codex", "plugin", "add"]:
                raise KeyboardInterrupt
            return result
        with patch.object(setup, "run", side_effect=interrupt), self.assertRaises(KeyboardInterrupt):
            setup.ensure_codex(checkout, self.cache)
        self.assertEqual(setup.ensure_codex(checkout, self.cache).state, "READY")
        self.assertEqual(setup.rollback_provider("Codex", self.cache).state, "READY")
        self.assertEqual((self.codex_plugins, self.codex_marketplaces), ([], []))

    def test_another_profile_cannot_rollback_the_original_receipt(self):
        checkout = self._setup_checkout()
        for cli, name, variable, install in (
            ("codex", "Codex", "CODEX_HOME", setup.ensure_codex),
            ("claude", "Claude Code", "CLAUDE_CONFIG_DIR", setup.ensure_claude),
        ):
            self.assertEqual(install(checkout, self.cache).state, "READY")
            with patch.dict(os.environ, {variable: str(self.root / "second")}):
                before = len(self.calls)
                self.assertEqual(setup.rollback_provider(name, self.cache).state, "READY")
                self.assertEqual(self.calls[before:], [])
            self.assertTrue(setup.ProviderReceipt.load(cli, self.cache).owns("plugin", checkout.path))

    def test_legacy_receipt_requires_its_original_profile_to_be_identified(self):
        checkout = self._setup_checkout()
        setup.save_json(self.cache / "setup-state.json", {"schemaVersion": 1, "providers": {
            "codex": {"marketplaceOwned": True, "pluginOwned": True, "marketplaceRoot": str(checkout.path)},
        }})
        self.assertEqual(setup.legacy_provider_receipts(self.cache)[0].state, "SKIPPED")
        self.assertFalse(setup.ProviderReceipt.load("codex", self.cache).roots)
        self.assertEqual(setup.legacy_provider_receipts(self.cache, "codex")[0].state, "READY")
        self.assertTrue(setup.ProviderReceipt.load("codex", self.cache).owns("plugin", checkout.path))
        self.assertEqual(setup.legacy_provider_receipts(self.cache), [])

    def test_rollback_keeps_provider_opt_outs(self):
        checkout = self._setup_checkout()
        setup.ensure_codex(checkout, self.cache)
        setup.ensure_claude(checkout, self.cache)
        self.codex_plugins[0]["enabled"] = False
        self.claude_settings["enabledPlugins"][setup.PLUGIN_ID] = False
        self._save_claude_files()
        for name, install in (("Codex", setup.ensure_codex), ("Claude Code", setup.ensure_claude)):
            self.assertEqual(setup.rollback_provider(name, self.cache).state, "SKIPPED")
            self.assertEqual(install(checkout, self.cache).state, "SKIPPED")

    def test_codex_repairs_only_an_owned_skill_cache(self):
        checkout = self._setup_checkout()
        setup.ensure_codex(checkout, self.cache)
        skill = self.home / ".codex/plugins/cache/plugins/rcc/0.6.1/skills" / setup.SKILL_FILES[1]
        skill.unlink()
        self.assertEqual(setup.ensure_codex(checkout, self.root / "no-receipt").state, "BLOCKED")
        self.assertFalse(skill.exists())
        self.assertEqual(setup.ensure_codex(checkout, self.cache).state, "READY")
        self.assertTrue(skill.is_file())

    def test_mixed_claude_sources_block_before_uninstall(self):
        checkout = self._setup_checkout()
        setup.ensure_claude(checkout, self.cache)
        self.claude_settings["extraKnownMarketplaces"]["plugins"] = {
            "source": {"source": "directory", "path": str(self.root / "another")},
        }
        self._save_claude_files()
        self.assertEqual(setup.rollback_provider("Claude Code", self.cache).state, "BLOCKED")
        self.assertTrue(setup.claude_plugin_enabled(self.home))

    def test_claude_reinstalls_after_moving_the_marketplace(self):
        checkout = self._setup_checkout()
        setup.ensure_claude(checkout, self.cache)
        new = self.root / "new-pin"
        shutil.copytree(checkout.path, new)
        result = setup.ensure_claude(setup.PinnedCheckout("0" * 40, new), self.cache)
        self.assertEqual(result.state, "READY", result.detail)
        self.assertTrue(setup.ProviderReceipt.load("claude", self.cache).owns("plugin", new))
        self.assertTrue(setup.claude_plugin_enabled(self.home))

    def test_claude_retains_receipt_while_registry_lists_marketplace(self):
        checkout = self._setup_checkout()
        setup.ensure_claude(checkout, self.cache)
        def keep_registration(args, **kwargs):
            if args[:3] == ["claude", "plugin", "marketplace"] and args[3] == "remove":
                self.claude_settings["extraKnownMarketplaces"].clear()
                self._save_claude_files()
                return subprocess.CompletedProcess(args, 0, "", "")
            return self.fake_run(args, **kwargs)
        with patch.object(setup, "run", side_effect=keep_registration):
            self.assertEqual(setup.rollback_provider("Claude Code", self.cache).state, "BLOCKED")
        self.assertTrue(setup.ProviderReceipt.load("claude", self.cache).owns("marketplace", checkout.path))

    def test_registration_uses_latest_report_for_the_service_directory(self):
        event = ("[13:26:26.855] INFO (#503): Workflows registered\n"
                 f"  {{ directory: '{self.workflow_root}', workflows: [ 'luna-factory@1' ] }}\n")
        def status(text, fresh=True):
            return setup.registration_from_log(text, self.workflow_root, 100, 200, fresh)
        self.assertEqual(status(event), "REGISTERED")
        self.assertIsNone(status(event, False))
        self.assertIsNone(status(event.replace(str(self.workflow_root), "/other")))
        self.assertEqual(status(event + event.replace("luna-factory@1", "another@1")), "ABSENT")
        self.assertEqual(status(event + "[13:27:00.000] INFO (#504): Workflows are off\n"), "OFF")


if __name__ == "__main__":
    unittest.main()
