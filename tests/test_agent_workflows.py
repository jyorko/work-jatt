"""Scratch-home checks for provider skills, the tester MCP and Luna Factory."""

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
        self.sources = {
            "luna-factory-v2.ts": "plugins/luna-factory-t3/workflows/luna-factory-v2.ts",
            "v2/proof.ts": "plugins/luna-factory-t3/workflows/v2/proof.ts",
            "v3/engine.ts": "plugins/luna-factory-t3/workflows/v3/engine.ts",
            "v3/extra.ts": "plugins/luna-factory-t3/workflows/v3/extra.ts",
            "luna-factory.ts": "plugins/luna-factory-t3/workflows/luna-factory.ts",
            "luna-factory-policy/SKILL.md": "plugins/luna-factory/skills/luna-factory/SKILL.md",
            "luna-factory-policy/references/routing-and-evidence.md":
                "plugins/luna-factory/skills/luna-factory/references/routing-and-evidence.md",
            "user-skills/luna-factory-t3/SKILL.md":
                "plugins/luna-factory-t3/skills/luna-factory-t3/SKILL.md",
        }
        for relative, source in self.sources.items():
            path = self.upstream / source
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"// {relative}\n")
        (self.upstream / self.sources["luna-factory.ts"]).write_text('workflow("luna-factory", { version: 1 })')
        (self.upstream / self.sources["luna-factory-v2.ts"]).write_text(
            'workflow("luna-factory", { version: 2 })\nworkflow("luna-factory-v2", { version: 2 })\n'
            'workflow("luna-factory-v3", { version: 3 })'
        )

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
            for relative, source in self.sources.items():
                if relative.startswith("user-skills/"):
                    destination = Path(env["LUNA_FACTORY_T3_SKILL_DIR"]) / "SKILL.md"
                else:
                    destination = stage_root / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(self.checkout_path / source, destination)
            return subprocess.CompletedProcess(args, 0, f"Installed Luna Factory for T3 at {args[-1]}\n", "")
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
            setup.ensure_luna_workflows(checkout, self.home / ".cache/work-jatt", self.workflow_root, self.home),
        ]

    def _pstack(self, revision="a" * 40):
        source = self.cache / "pstack" / revision
        (self.root / ".devcontainer/pstack.lock").write_text(revision)
        shutil.copyfile(SCRIPT.parents[1] / "pstack-models.md", self.root / ".devcontainer/pstack-models.md")
        for path in ("skills/bro/SKILL.md", "skills/bro/agents/openai.yaml", "skills/setup-pstack/SKILL.md",
                     "skills/poteto-mode/SKILL.md", "docs/harness/claude-code.md"):
            (source / path).parent.mkdir(parents=True, exist_ok=True)
            (source / path).write_text(path)
        (source / "plugin.json").write_text('{"name":"pstack"}')
        return setup.PinnedCheckout(revision, source)

    def test_pstack_installs_and_repairs_skills_without_clobbering_custom_rules(self):
        checkout = self._pstack()
        codex = self.home / ".agents"
        claude = self.home / "other claude profile"
        (claude / "rules").mkdir(parents=True)
        custom = claude / "rules/pstack-models.md"
        custom.write_text("my role settings")
        with patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(claude)), \
                patch.object(setup, "ensure_checkout", return_value=checkout) as fetch:
            self.assertEqual([r.state for r in setup.setup_pstack(self.cache, False)], ["READY"] * 3)
            fetch.assert_called_once_with("a" * 40, self.cache / "pstack", setup.PSTACK_UPSTREAM)
            first = (codex / "skills/bro").lstat().st_ino
            (claude / "skills/bro").unlink()
            setup.setup_pstack(self.cache, False)
            self.assertEqual((codex / "skills/bro").lstat().st_ino, first)
            for profile in (codex, claude):
                bro = profile / "skills/bro"
                self.assertEqual((bro / "SKILL.md").read_text(), "skills/bro/SKILL.md")
                self.assertTrue((bro / "../../docs/harness/claude-code.md").is_file())
            rule = codex / "pstack-models.md"
            self.assertIn("swarm workers: inherit-parent", rule.read_text())
            self.assertEqual(custom.read_text(), "my role settings")
            rule.write_text("changed")
            replacement = claude / "skills/bro"
            replacement.unlink()
            replacement.symlink_to(self.root / "different-source")
            setup.setup_pstack(self.cache, True)
            self.assertEqual(rule.read_text(), "changed")
            self.assertEqual(custom.read_text(), "my role settings")
            self.assertTrue(replacement.is_symlink())
            self.assertFalse((codex / "skills/bro").is_symlink())
            self.assertEqual(fetch.call_count, 2)

    def test_codex_alias_copies_the_skill_and_invocation_policy_and_respects_profiles(self):
        checkout = self._pstack()
        profile = self.root / "custom codex"
        alias = profile / "skills/bro"
        with patch.dict(os.environ, CODEX_HOME=str(profile)):
            self.assertEqual(setup.codex_bro_alias(self.cache, checkout).state, "READY")
            self.assertFalse(alias.is_symlink())
            for relative in ("SKILL.md", "agents/openai.yaml"):
                path = alias / relative
                self.assertFalse(path.is_symlink())
                self.assertEqual(path.read_bytes(), (checkout.path / "skills/bro" / relative).read_bytes())
            (alias / "agents/openai.yaml").unlink()
            setup.codex_bro_alias(self.cache, checkout)
            self.assertTrue((alias / "agents/openai.yaml").is_file())
        setup.codex_bro_alias(self.cache, None)
        self.assertTrue(alias.exists())
        with patch.dict(os.environ, CODEX_HOME=str(profile)):
            setup.codex_bro_alias(self.cache, None)
        self.assertFalse(alias.exists())

    def test_codex_bro_preserves_user_owned_and_edited_skills(self):
        checkout = self._pstack()
        alias = self.home / ".codex/skills/bro"
        alias.mkdir(parents=True)
        existing = alias / "SKILL.md"
        existing.write_text("user-owned")
        self.assertEqual(setup.codex_bro_alias(self.cache, checkout).state, "SKIPPED")
        setup.codex_bro_alias(self.cache, None)
        self.assertEqual(existing.read_text(), "user-owned")
        shutil.rmtree(alias)
        setup.codex_bro_alias(self.cache, checkout)
        existing.write_text("changed")
        self.assertEqual(setup.codex_bro_alias(self.cache, checkout).state, "SKIPPED")
        self.assertEqual(setup.codex_bro_alias(self.cache, None).state, "SKIPPED")
        self.assertEqual(existing.read_text(), "changed")

    def test_provider_wrapper_orders_registration_and_service_and_forwards_rollback(self):
        wrapper = self.root / "setup-provider-plugins.sh"
        shutil.copyfile(SCRIPT.with_name(wrapper.name), wrapper)
        (self.root / "ensure-agent-workflows.py").write_text(
            'import sys\nprint("provider", *sys.argv[1:])\n')
        (self.root / "setup-nrt-tester.sh").write_text('echo "service" "$@"\n')
        for args, expected in (
            ([], ["provider", "service"]),
            (["--rollback"], ["provider --rollback", "service --rollback"]),
            (["--bind-legacy-profile", "claude"], ["provider --bind-legacy-profile claude"]),
        ):
            actual = subprocess.run(["/bin/bash", str(wrapper), *args], check=True, capture_output=True,
                                    text=True, env={**self.env, "PATH": f"{Path(sys.executable).parent}:/bin:/usr/bin"})
            self.assertEqual(actual.stdout.splitlines(), expected)

    def test_pstack_pin_change_preserves_collisions_and_offline_rollback(self):
        profile = self.home / ".agents"
        models = profile / "pstack-models.md"
        unrelated = profile / "skills/bro"
        unrelated.mkdir(parents=True)
        (unrelated / "SKILL.md").write_text("preexisting")
        for revision in "ab":
            checkout = self._pstack(revision * 40)
            result = setup.pstack_profile(profile, models, self.cache, checkout)
            self.assertEqual(result.state, "SKIPPED")
            self.assertEqual((profile / "skills/setup-pstack").resolve(), checkout.path / "skills/setup-pstack")
        self.assertTrue(models.exists())
        setup.pstack_profile(profile, models, self.cache, None)
        self.assertFalse(models.exists())
        self.assertEqual((unrelated / "SKILL.md").read_text(), "preexisting")
        self.assertFalse((profile / "skills/setup-pstack").is_symlink())

    def test_pstack_pin_validates_the_origin_revision_and_skill_files(self):
        checkout = self._pstack()
        def validate(origin):
            with patch.object(setup, "checked_git", side_effect=[origin, checkout.revision, ""]):
                setup.validate_checkout(checkout.path, checkout.revision, setup.PSTACK_UPSTREAM)
        validate(setup.PSTACK_UPSTREAM)
        with self.assertRaises(setup.SetupError):
            validate(setup.UPSTREAM)
        (checkout.path / "skills/bro/SKILL.md").unlink()
        with self.assertRaises(setup.SetupError):
            validate(setup.PSTACK_UPSTREAM)

    def test_user_mcp_repair_and_rollback_are_scoped_and_idempotent(self):
        codex = self.home / "custom codex/config.toml"
        claude = self.home / "custom claude/.claude.json"
        codex.parent.mkdir()
        claude.parent.mkdir()
        url = "http://127.0.0.1:8080/mcp"
        def fake_mcp(args):
            if args == ["codex", "mcp", "add", "nrt-tester", "--url", url]:
                codex.write_text(f'[mcp_servers.nrt-tester]\nurl = "{url}"\n')
            elif args == ["claude", "mcp", "add", "--scope", "user", "--transport", "http", "nrt-tester", url]:
                claude.write_text(json.dumps({"mcpServers": {"nrt-tester": {"url": url, "type": "http"}}}))
            elif args == ["codex", "mcp", "remove", "nrt-tester"]:
                codex.write_text("")
            elif args == ["claude", "mcp", "remove", "--scope", "user", "nrt-tester"]:
                claude.write_text("{}")
            else:
                self.fail(f"unexpected command: {args}")

        with patch.dict(os.environ, CODEX_HOME=str(codex.parent), CLAUDE_CONFIG_DIR=str(claude.parent)), \
                patch.object(setup, "run", side_effect=fake_mcp) as cli:
            for provider in ("codex", "claude"):
                for _ in range(2):
                    self.assertEqual(setup.configure_tester(provider, self.cache, False).state, "READY")
            self.assertEqual(cli.call_count, 2)
            codex.unlink()
            self.assertEqual(setup.configure_tester("codex", self.cache, False).state, "READY")
            for provider in ("codex", "claude"):
                for _ in range(2):
                    self.assertEqual(setup.configure_tester(provider, self.cache, True).state, "READY")
            self.assertEqual(cli.call_count, 5)

    def test_copilot_bootstrap_before_cli_install_preserves_other_servers(self):
        profile = self.home / ".copilot"
        path = profile / "mcp-config.json"
        self.assertFalse(profile.exists())
        self.assertEqual(setup.configure_tester("copilot", self.cache, False).state, "READY")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        config = json.loads(path.read_text())
        self.assertEqual(config["mcpServers"]["nrt-tester"],
                         {"type": "http", "tools": ["*"], "url": setup.TESTER_URL})
        config["mcpServers"]["other"] = {"type": "http", "url": "http://localhost:8888"}
        path.write_text(json.dumps(config))
        before = path.stat().st_ino
        self.assertEqual(setup.configure_tester("copilot", self.cache, False).state, "READY")
        self.assertEqual(path.stat().st_ino, before)
        self.assertEqual(setup.configure_tester("copilot", self.cache, True).state, "READY")
        del config["mcpServers"]["nrt-tester"]
        self.assertEqual(json.loads(path.read_text()), config)
        self.assertEqual(self.calls, [])

    def test_copilot_cli_uses_custom_home_and_preserves_user_tool_selection(self):
        path = self.home / "copilot profile/mcp-config.json"
        path.parent.mkdir()
        entry = {"url": setup.TESTER_URL, "type": "http", "tools": ["*"]}
        def register(args):
            self.assertEqual(args, ["copilot", "mcp", "add", "--transport", "http",
                                    "nrt-tester", setup.TESTER_URL])
            path.write_text(json.dumps({"mcpServers": {"nrt-tester": entry}}))

        with patch.dict(os.environ, COPILOT_HOME=str(path.parent)), \
                patch.object(setup.shutil, "which", return_value="/stub/copilot"), \
                patch.object(setup, "run", side_effect=register) as command:
            self.assertEqual(setup.configure_tester("copilot", self.cache, False).state, "READY")
            entry["tools"] = ["check_verint_lab_readiness"]
            path.write_text(json.dumps({"mcpServers": {"nrt-tester": entry}}))
            for rollback in (False, True):
                self.assertEqual(setup.configure_tester("copilot", self.cache, rollback).state, "SKIPPED")
            self.assertEqual(setup.tester_entry(path, "copilot"), entry)
            self.assertEqual(command.call_count, 1)

    def test_user_mcp_preserves_disabled_custom_and_preexisting_registrations(self):
        codex = self.home / ".codex/config.toml"
        codex.parent.mkdir()
        codex.write_text('[mcp_servers.nrt-tester]\nurl = "http://localhost:1777/mcp"\nenabled = false\n')
        claude = self.home / ".claude.json"
        claude.write_text(json.dumps({"mcpServers": {"nrt-tester": {"url": setup.TESTER_URL, "type": "http"}}}))
        self.assertEqual(setup.configure_tester("codex", self.cache, False).state, "SKIPPED")
        self.assertEqual(setup.configure_tester("claude", self.cache, False).state, "READY")
        self.assertEqual(setup.configure_tester("claude", self.cache, True).state, "READY")
        self.assertEqual(self.calls, [])
        self.assertIn("nrt-tester", claude.read_text())

    def test_mcp_registration_precedes_fetch_and_does_not_require_the_tester_checkout(self):
        with patch.object(setup, "configure_tester", return_value=setup.ComponentResult("MCP", "READY", "")) as mcp, \
                patch.object(setup, "ensure_checkout", side_effect=setup.SetupError("offline")), \
                patch.object(sys, "argv", [str(SCRIPT)]), contextlib.redirect_stdout(io.StringIO()):
            setup.main()
            self.assertEqual([c.args for c in mcp.call_args_list],
                             [("codex", self.cache, False), ("claude", self.cache, False),
                              ("copilot", self.cache, False)])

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

    def test_official_installer_outputs_and_registration_are_required(self):
        checkout = self._setup_checkout()
        with patch.dict(os.environ, {"LUNA_FACTORY_T3_SKILL_DIR": str(self.home / "other-skill")}):
            staged = setup.staged_luna_files(checkout)
        self.assertFalse((self.home / "other-skill").exists())
        self.assertEqual(set(staged), set(self.sources))
        self.assertLess(list(staged).index("v3/engine.ts"), list(staged).index("luna-factory-v2.ts"))
        self.assertIn(("bash", str(checkout.path / setup.LUNA_INSTALLER), checkout.revision), self.calls)
        helper = self.sources.pop("v3/engine.ts")
        with self.assertRaisesRegex(setup.SetupError, "v3/engine.ts"):
            setup.staged_luna_files(checkout)
        self.sources["v3/engine.ts"] = helper
        entry = checkout.path / self.sources["luna-factory-v2.ts"]
        entry.write_text(entry.read_text().replace("luna-factory-v3", "other"))
        with self.assertRaisesRegex(setup.SetupError, "luna-factory-v3@3"):
            setup.staged_luna_files(checkout)

    def test_legacy_receipt_upgrades_to_full_bundle_and_repeated_start_is_noop(self):
        checkout = self._setup_checkout()
        staged = setup.staged_luna_files(checkout)
        legacy = {name: content for name, content in staged.items()
                  if name.startswith(("luna-factory-policy/", "user-skills/")) or name == "luna-factory.ts"}
        legacy["user-skills/luna-factory-t3/SKILL.md"] = b"old skill"
        with patch.object(setup, "staged_luna_files", return_value=legacy):
            self.assertEqual(setup.ensure_luna_workflows(checkout, self.cache).state, "REPAIRED")
        receipt_path = setup.workflow_state_path(self.workflow_root, self.home, self.cache)
        self.assertEqual(len(json.loads(receipt_path.read_text())["files"]), 4)
        original = self.workflow_root / "luna-factory.ts"
        inode = original.stat().st_ino
        unrelated = self.workflow_root / "unrelated.ts"
        unrelated.write_text("custom")
        adopted = self.workflow_root / "v2/proof.ts"
        adopted.parent.mkdir()
        adopted.write_bytes(staged["v2/proof.ts"])
        self.assertEqual(setup.ensure_luna_workflows(checkout, self.cache).state, "REPAIRED")
        self.assertEqual(original.stat().st_ino, inode)
        self.assertEqual(set(json.loads(receipt_path.read_text())["files"]), set(staged))
        for relative, content in staged.items():
            self.assertEqual(setup.workflow_destination(self.workflow_root, self.home, relative).read_bytes(), content)
        before = {name: setup.workflow_destination(self.workflow_root, self.home, name).stat().st_mtime_ns for name in staged}
        self.assertEqual(setup.ensure_luna_workflows(checkout, self.cache).state, "READY")
        self.assertEqual(before, {
            name: setup.workflow_destination(self.workflow_root, self.home, name).stat().st_mtime_ns for name in staged
        })
        self.assertEqual(setup.rollback_workflows(self.cache).state, "READY")
        self.assertEqual(unrelated.read_text(), "custom")
        self.assertEqual(adopted.read_bytes(), staged["v2/proof.ts"])
        self.assertFalse((self.workflow_root / "v3/engine.ts").exists())
        self.assertFalse(original.exists())

    def test_unmanaged_older_workflow_blocks_upgrade_before_writes(self):
        checkout = self._setup_checkout()
        entry = self.workflow_root / "luna-factory-v2.ts"
        entry.parent.mkdir(parents=True)
        entry.write_bytes(b"custom V2")
        result = setup.ensure_luna_workflows(checkout, self.cache)
        self.assertEqual(result.state, "BLOCKED")
        self.assertEqual(entry.read_bytes(), b"custom V2")
        self.assertFalse((self.workflow_root / "v3/engine.ts").exists())
        self.assertFalse((self.home / ".agents/skills/luna-factory-t3").exists())

    def test_receipt_cannot_remove_outside_files(self):
        checkout = self._setup_checkout()
        setup.ensure_luna_workflows(checkout, self.cache)
        receipt_path = setup.workflow_state_path(self.workflow_root, self.home, self.cache)
        receipt = json.loads(receipt_path.read_text())
        outside = self.workflow_root.parent / "outside"
        outside.write_bytes((self.workflow_root / "v3/engine.ts").read_bytes())
        for name in ("../outside", str(outside), "user-skills/other/SKILL.md", "./v3/engine.ts"):
            with self.subTest(name=name):
                bad = {**receipt, "files": {**receipt["files"], name: receipt["files"]["v3/engine.ts"]}}
                receipt_path.write_text(json.dumps(bad))
                self.assertEqual(setup.rollback_workflows(self.cache).state, "BLOCKED")
                self.assertTrue(outside.exists())
                self.assertTrue((self.workflow_root / "v3/engine.ts").exists())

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
        bootstrap = (repo / ".devcontainer/scripts/bootstrap-devcontainer.sh").read_text()
        runtime = (repo / ".devcontainer/scripts/ensure-devcontainer.sh").read_text()
        task = (repo / ".vscode/install-t3-service.sh").read_text()
        self.assertLess(bootstrap.index("run_script install-claude-code.sh"),
                        bootstrap.index("run_script setup-provider-plugins.sh"))
        self.assertLess(bootstrap.index("run_script setup-provider-plugins.sh"),
                        bootstrap.index("run_script stage-josh-room.sh"))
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
        result = setup.ensure_luna_workflows(checkout, self.home / ".cache/work-jatt")
        self.assertEqual(result.state, "BLOCKED")
        self.assertEqual(target.read_text(), "user-owned workflow\n")
        self.assertFalse((self.workflow_root / "luna-factory-policy/SKILL.md").exists())

    def test_rollback_removes_only_workflows_created_by_setup(self):
        checkout = self._setup_checkout()
        adopted = self.workflow_root / "luna-factory.ts"
        adopted.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(checkout.path / "plugins/luna-factory-t3/workflows/luna-factory.ts", adopted)
        result = setup.ensure_luna_workflows(checkout, self.home / ".cache/work-jatt")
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
        staged = setup.staged_luna_files(checkout)
        adopted_relative = "luna-factory.ts"
        adopted = setup.workflow_destination(self.workflow_root, self.home, adopted_relative)
        adopted.parent.mkdir(parents=True)
        adopted.write_bytes(staged[adopted_relative])
        setup.ensure_luna_workflows(checkout, self.cache, self.workflow_root, self.home)
        originals = {
            relative: setup.workflow_destination(self.workflow_root, self.home, str(relative)).read_bytes()
            for relative in self.sources
        }
        next_pin = {relative: b"next pin" for relative in staged}
        with patch.object(setup, "staged_luna_files", return_value=next_pin):
            self.assertEqual(setup.ensure_luna_workflows(checkout, self.cache, self.workflow_root, self.home).state, "BLOCKED")
        self.assertEqual(originals, {
            relative: setup.workflow_destination(self.workflow_root, self.home, str(relative)).read_bytes()
            for relative in self.sources
        })

    def test_interrupted_workflow_publish_keeps_ownership_on_retry_or_rollback(self):
        checkout = self._setup_checkout()
        publish = os.link
        for retry in (True, False):
            with self.subTest(retry=retry):
                def interrupt(src, dst):
                    if Path(dst).name == "luna-factory.ts":
                        raise OSError("simulated interruption after the first file")
                    publish(src, dst)
                with patch.object(setup.os, "link", side_effect=interrupt):
                    self.assertEqual(setup.ensure_luna_workflows(checkout, self.cache).state, "BLOCKED")
                self.assertTrue((self.workflow_root / "v3/engine.ts").exists())
                if retry:
                    self.assertEqual(setup.ensure_luna_workflows(checkout, self.cache).state, "REPAIRED")
                self.assertEqual(setup.rollback_workflows(self.cache).state, "READY")
                self.assertFalse(any(setup.workflow_destination(self.workflow_root, self.home, str(p)).exists() for p in self.sources))

    def test_rollback_preflights_workflow_directories(self):
        setup.ensure_luna_workflows(self._setup_checkout(), self.cache)
        directory = self.workflow_root / "luna-factory-policy"
        directory.rename(self.root / "original")
        directory.symlink_to(self.root / "original", target_is_directory=True)
        self.assertEqual(setup.rollback_workflows(self.cache).state, "BLOCKED")
        self.assertTrue(all(setup.workflow_destination(self.workflow_root, self.home, str(p)).exists() for p in self.sources))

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
                 f"  {{ directory: '{self.workflow_root}', workflows: [ 'luna-factory@1', 'luna-factory@2',\n"
                 "    'luna-factory-v2@2', 'luna-factory-v3@3' ] }\n")
        def status(text, fresh=True):
            return setup.registration_from_log(text, self.workflow_root, 100, 200, fresh)
        self.assertEqual(status(event), "REGISTERED")
        for tag in setup.LUNA_REGISTRATIONS:
            self.assertEqual(status(event.replace(tag, tag + "0")), "ABSENT")
        self.assertIsNone(status(event + "[13:27:00.000] WARN (#504): Workflow definitions have problems\n"))
        self.assertIsNone(status(event, False))
        started = setup.datetime(2026, 1, 5, 13, 26, 20).timestamp()
        listen = "[13:26:21.000] INFO (#27): Listening on http://127.0.0.1:1234\n"
        prior = "[12:05:45.000] INFO (#27): Running database migrations\n"
        def startup(text):
            return setup.registration_from_log(text, self.workflow_root, started, started + 10, False)
        self.assertEqual(startup(prior + listen + event), "REGISTERED")
        self.assertIsNone(startup(prior + event + listen))
        self.assertIsNone(startup(listen.replace("13:26:21", "13:19:00") + event))
        self.assertEqual(startup(listen.replace("Listening on http://127.0.0.1:1234", "Running database migrations")
                                 + event + listen), "REGISTERED")
        self.assertIsNone(status(event.replace(str(self.workflow_root), "/other")))
        self.assertEqual(status(event + event.replace("luna-factory@1", "another@1")), "ABSENT")
        self.assertEqual(status(event + "[13:27:00.000] INFO (#504): Workflows are off\n"), "OFF")


if __name__ == "__main__":
    unittest.main()
