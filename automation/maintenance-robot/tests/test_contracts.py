"""Checks that the allowlists, the repository, and the workflow agree. No network access."""

from __future__ import annotations

import fnmatch
import json
from pathlib import Path
import re
import sys
import unittest

ROBOT_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ROBOT_ROOT.parents[1]
sys.path.insert(0, str(ROBOT_ROOT / "src"))

from maintenance_robot import github_actions, plugins_pin, python_packages  # noqa: E402
from maintenance_robot.common import SHA, SHA256, semver  # noqa: E402
from maintenance_robot.env_files import read_env  # noqa: E402
from maintenance_robot.report import PHASES  # noqa: E402

WORKFLOW = REPO_ROOT / ".github/workflows/rcc-maintenance.yml"


def allowlist(name):
    return json.loads((ROBOT_ROOT / "allowlists" / name).read_text(encoding="utf-8"))


def add_paths():
    text = WORKFLOW.read_text(encoding="utf-8")
    block = text.split("add-paths: |\n", 1)[1]
    return [line.strip() for line in block.splitlines() if line.startswith("            ") and line.strip()]


def editable_files():
    """Every file a phase may write, according to the allowlists."""
    files = [allowlist("plugins_pin.json")["lockfile"], *allowlist("plugins_pin.json")["references"],
             allowlist("josh_room.json")["pin_file"], allowlist("rcc.json")["pin_file"]]
    for policy in allowlist("python_packages.json")["packages"].values():
        files += policy["targets"]
    files.append(allowlist("uv_tool.json")["conda_file"])
    workflows = REPO_ROOT / allowlist("github_actions.json")["workflows_dir"]
    files += [str(path.relative_to(REPO_ROOT)) for path in workflows.glob("*.yml")]
    files += [str(path.relative_to(REPO_ROOT)) for path in (REPO_ROOT / ".github/actions").glob("*/action.yml")]
    return files


class ContractTests(unittest.TestCase):
    def test_workflow_proposes_every_file_a_phase_may_edit(self):
        patterns = add_paths()
        for relative in editable_files():
            with self.subTest(relative=relative):
                self.assertTrue(any(fnmatch.fnmatch(relative, pattern.replace("**", "*")) for pattern in patterns))

    def test_pin_files_have_the_shapes_the_phases_parse(self):
        lock = (REPO_ROOT / allowlist("plugins_pin.json")["lockfile"]).read_text(encoding="utf-8").strip()
        self.assertRegex(lock, SHA)
        for relative in allowlist("plugins_pin.json")["references"]:
            self.assertIn(lock, (REPO_ROOT / relative).read_text(encoding="utf-8"))
        josh = read_env(REPO_ROOT / allowlist("josh_room.json")["pin_file"])
        self.assertIsNotNone(semver(josh["VERSION"]))
        self.assertRegex(josh["EXPECTED_SHA256"], SHA256)
        rcc = read_env(REPO_ROOT / allowlist("rcc.json")["pin_file"])
        self.assertIsNotNone(semver(rcc["RCC_VERSION"]))
        self.assertRegex(rcc["RCC_LINUX64_SHA256"], SHA256)
        cap = allowlist("rcc.json")["max_major"]
        if cap is not None:
            self.assertLessEqual(semver(rcc["RCC_VERSION"])[0], cap)
        for package, policy in allowlist("python_packages.json")["packages"].items():
            pattern = python_packages.pin_pattern(package)
            for target in policy["targets"]:
                with self.subTest(package=package, target=target):
                    self.assertEqual(len(pattern.findall((REPO_ROOT / target).read_text())), 1)

    def test_conda_yaml_pins_the_uv_tool_with_one_linux_lock(self):
        from maintenance_robot.uv_tool import read_lock

        relative = allowlist("uv_tool.json")["conda_file"]
        lock = read_lock((REPO_ROOT / relative).read_text(encoding="utf-8"), relative)
        self.assertIsNotNone(semver(lock["version"]))
        self.assertEqual(lock["target"], "x86_64-unknown-linux-gnu")
        self.assertRegex(lock["archive"], SHA256)
        self.assertRegex(lock["binary"], SHA256)

    def test_rcc_version_lives_only_in_rcc_env(self):
        for path in (REPO_ROOT / ".github").rglob("*.yml"):
            text = path.read_text(encoding="utf-8")
            with self.subTest(path=path.name):
                self.assertNotRegex(text, r"RCC_VERSION:\s*v?\d")
                self.assertNotRegex(text, r"RCC_LINUX64_SHA256:\s*[0-9a-f]{64}")

    def test_every_third_party_action_in_use_is_allowlisted(self):
        policies = allowlist("github_actions.json")["actions"]
        for relative in editable_files():
            if not relative.startswith(".github/"):
                continue
            for line in (REPO_ROOT / relative).read_text(encoding="utf-8").splitlines():
                match = github_actions.USES.match(line)
                if match and not match["repo"].startswith("."):
                    with self.subTest(relative=relative, repo=match["repo"]):
                        self.assertIn(match["repo"], policies)

    def test_phase_registry_matches_allowlist_files(self):
        names = {name for name, _, _ in PHASES}
        self.assertEqual(names, {"plugins_pin", "josh_room", "rcc", "github_actions", "python_packages", "uv_tool"})
        expected = {"plugins_pin.json", "josh_room.json", "rcc.json", "github_actions.json", "python_packages.json",
                    "uv_tool.json"}
        self.assertEqual({path.name for path in (ROBOT_ROOT / "allowlists").glob("*.json")}, expected)

    def test_robot_environment_comes_from_conda_yaml(self):
        """RCC uses the first existing environmentConfigs entry. The robot bumps conda.yaml, so a freeze must
        never shadow it: not a committed one, and not output/ (rewritten on every run, which would make the
        workflow's post-update check rebuild the pre-update environment)."""
        text = (ROBOT_ROOT / "robot.yaml").read_text(encoding="utf-8")
        configs = re.findall(r"^\s+-\s+(\S+)\s*$", text.split("environmentConfigs:", 1)[1].split("\n\n", 1)[0], re.M)
        self.assertEqual(configs[-1], "conda.yaml")
        for entry in configs[:-1]:
            with self.subTest(entry=entry):
                self.assertFalse(entry.startswith("output/"), "freezes under artifactsDir shadow the updated conda.yaml")
                self.assertFalse((ROBOT_ROOT / entry).exists(), f"{entry} would shadow conda.yaml; delete it")

    def test_setup_script_exposes_what_the_plugins_phase_reuses(self):
        setup = plugins_pin.load_setup_module(REPO_ROOT)
        self.assertEqual(setup.UPSTREAM, "https://github.com/joshyorko/plugins.git")
        for name in ("ensure_checkout", "staged_v1_files", "SetupError", "PLUGIN_RELATIVE_PATH"):
            self.assertTrue(hasattr(setup, name), name)


if __name__ == "__main__":
    unittest.main()
