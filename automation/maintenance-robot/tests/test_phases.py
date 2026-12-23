"""Synthetic checks for the Josh Room, RCC, GitHub Actions, and Python package phases."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from maintenance_robot import github_actions, josh_room, python_packages, rcc_release  # noqa: E402
from maintenance_robot.common import GitHub, MaintenanceError, PhaseResult  # noqa: E402
from maintenance_robot.env_files import read_env, write_env  # noqa: E402
from maintenance_robot.report import render_pr_body, run_phases, to_report  # noqa: E402

DIGEST = hashlib.sha256(b"synthetic vsix").hexdigest()
OTHER = "e" * 64


def release(tag, *, assets=(), prerelease=False, draft=False):
    return {"tag_name": tag, "prerelease": prerelease, "draft": draft,
            "html_url": f"https://github.com/example/releases/tag/{tag}", "assets": list(assets)}


class FakeGitHub:
    def __init__(self, releases=None, texts=None, commits=None):
        self.releases = releases or {}
        self.texts = texts or {}
        self.commits = commits or {}

    def stable_releases(self, repo):
        return [item for item in self.releases[repo] if not item["prerelease"] and not item["draft"]]

    def text(self, url):
        return self.texts[url]

    def tag_commit(self, repo, tag):
        return self.commits[(repo, tag)]


class PhaseCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repo = Path(temporary.name) / "repo"
        self.allowlists = Path(temporary.name) / "allowlists"
        self.repo.mkdir()
        self.allowlists.mkdir()

    def write(self, relative, text):
        path = self.repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def allow(self, name, value):
        (self.allowlists / name).write_text(json.dumps(value))


class EnvFileTests(PhaseCase):
    def test_rewrites_values_and_keeps_comments_and_quoting(self):
        path = self.write("pins.env", '# keep me\nA="1"\nB=2\n')
        write_env(path, {"A": "3", "B": "4"})
        self.assertEqual(path.read_text(), '# keep me\nA="3"\nB=4\n')
        self.assertEqual(read_env(path), {"A": "3", "B": "4"})

    def test_missing_key_is_an_error_and_leaves_the_file(self):
        path = self.write("pins.env", "A=1\n")
        with self.assertRaises(MaintenanceError):
            write_env(path, {"B": "2"})
        self.assertEqual(path.read_text(), "A=1\n")


class JoshRoomTests(PhaseCase):
    SUMS = "https://example/SHA256SUMS"

    def setUp(self):
        super().setUp()
        self.pin = self.write(".devcontainer/josh-room.env", f'VERSION="1.0.8"\nEXPECTED_SHA256="{OTHER}"\n')
        self.allow("josh_room.json", {"repo": "joshyorko/josh-room", "pin_file": ".devcontainer/josh-room.env",
                                      "stage_script": ".devcontainer/scripts/stage-josh-room.sh"})
        self.staged = []

    def github(self, digest=DIGEST, sums=None, published=None):
        assets = [{"name": "josh-room-1.0.10.vsix", "digest": published or f"sha256:{digest}"},
                  {"name": "SHA256SUMS", "browser_download_url": self.SUMS}]
        return FakeGitHub(
            releases={"joshyorko/josh-room": [
                release("rcc-v18.20.0-controller-abc", prerelease=True),
                release("v1.0.10-standalone-vsix", assets=assets),
                release("v1.0.9-standalone-vsix"),
            ]},
            texts={self.SUMS: sums if sums is not None else f"{digest}  josh-room-1.0.10.vsix\n{OTHER}  other.whl\n"},
        )

    def runner(self, returncode=0):
        def run(args, **kwargs):
            self.staged.append(read_env(Path(kwargs["env"]["JOSH_ROOM_PIN_FILE"])))
            return subprocess.CompletedProcess(args, returncode, "", "checksum verification failed\n")
        return run

    def test_pins_newest_stable_vsix_after_staging_it(self):
        result = josh_room.update(self.repo, self.allowlists, github=self.github(), runner=self.runner())
        self.assertEqual(read_env(self.pin), {"VERSION": "1.0.10", "EXPECTED_SHA256": DIGEST})
        self.assertEqual(self.staged, [{"VERSION": "1.0.10", "EXPECTED_SHA256": DIGEST}])
        self.assertEqual((result.changes[0]["before"], result.changes[0]["after"]), ("1.0.8", "1.0.10"))

    def test_staging_environment_carries_no_tokens(self):
        seen = []

        def run(args, **kwargs):
            seen.append(kwargs["env"])
            return subprocess.CompletedProcess(args, 0, "", "")

        with unittest.mock.patch.dict("os.environ", {"GITHUB_TOKEN": "synthetic", "AWS_SECRET_ACCESS_KEY": "synthetic",
                                                     "PATH": "/usr/bin", "HTTPS_PROXY": "http://proxy"}):
            josh_room.update(self.repo, self.allowlists, github=self.github(), runner=run)
        self.assertNotIn("GITHUB_TOKEN", seen[0])
        self.assertNotIn("AWS_SECRET_ACCESS_KEY", seen[0])
        self.assertEqual((seen[0]["PATH"], seen[0]["HTTPS_PROXY"]), ("/usr/bin", "http://proxy"))

    def test_staging_failure_leaves_the_pin(self):
        before = self.pin.read_text()
        with self.assertRaisesRegex(MaintenanceError, "failed staging"):
            josh_room.update(self.repo, self.allowlists, github=self.github(), runner=self.runner(1))
        self.assertEqual(self.pin.read_text(), before)

    def test_missing_or_conflicting_checksums_are_rejected(self):
        for github in (self.github(sums=""), self.github(published=f"sha256:{OTHER}")):
            with self.subTest(), self.assertRaises(MaintenanceError):
                josh_room.update(self.repo, self.allowlists, github=github, runner=self.runner())
        self.assertEqual(self.staged, [])

    def test_never_downgrades(self):
        self.write(".devcontainer/josh-room.env", f'VERSION="2.0.0"\nEXPECTED_SHA256="{OTHER}"\n')
        result = josh_room.update(self.repo, self.allowlists, github=self.github(), runner=self.runner())
        self.assertFalse(result.updated)


class RccTests(PhaseCase):
    def setUp(self):
        super().setUp()
        self.pin = self.write("rcc.env", f"# canonical\nRCC_VERSION=18.20.0\nRCC_LINUX64_SHA256={OTHER}\n")
        self.allow("rcc.json", {"repo": "joshyorko/rcc", "asset": "rcc-linux64", "max_major": 18, "pin_file": "rcc.env"})

    def github(self, digest=f"sha256:{DIGEST}"):
        return FakeGitHub(releases={"joshyorko/rcc": [
            release("v19.0.0", assets=[{"name": "rcc-linux64", "digest": f"sha256:{OTHER}"}]),
            release("v18.21.0-rc1", prerelease=True),
            release("v18.21.0", assets=[{"name": "rcc-linux64", "digest": digest}]),
            release("v18.20.0", assets=[{"name": "rcc-linux64", "digest": f"sha256:{OTHER}"}]),
        ]})

    def test_moves_to_newest_release_within_the_major_cap(self):
        result = rcc_release.update(self.repo, self.allowlists, github=self.github())
        self.assertEqual(self.pin.read_text(), f"# canonical\nRCC_VERSION=18.21.0\nRCC_LINUX64_SHA256={DIGEST}\n")
        self.assertIn("v19.0.0", " ".join(result.notes))

    def test_null_major_cap_follows_the_newest_release(self):
        self.allow("rcc.json", {"repo": "joshyorko/rcc", "asset": "rcc-linux64", "max_major": None, "pin_file": "rcc.env"})
        result = rcc_release.update(self.repo, self.allowlists, github=self.github())
        self.assertEqual(read_env(self.pin), {"RCC_VERSION": "19.0.0", "RCC_LINUX64_SHA256": OTHER})
        self.assertEqual(result.changes[0]["after"], "19.0.0")

    def test_release_without_digest_leaves_the_pin(self):
        before = self.pin.read_text()
        with self.assertRaises(MaintenanceError):
            rcc_release.update(self.repo, self.allowlists, github=self.github(digest=""))
        self.assertEqual(self.pin.read_text(), before)


class GitHubActionsTests(PhaseCase):
    CHECKOUT = "a" * 40
    CACHE = "b" * 40

    def setUp(self):
        super().setUp()
        self.allow("github_actions.json", {"workflows_dir": ".github/workflows", "actions": {
            "actions/checkout": {"max_major": 7}, "actions/cache": {"max_major": 6}}})
        self.github = FakeGitHub(
            releases={
                "actions/checkout": [release("v7.0.1"), release("v6.0.0")],
                "actions/cache": [release("v7.0.0"), release("v6.1.0"), release("v6.2.0-beta", prerelease=True)],
            },
            commits={("actions/checkout", "v7.0.1"): self.CHECKOUT, ("actions/cache", "v6.1.0"): self.CACHE},
        )

    def test_pins_tags_and_stale_shas_and_preserves_layout(self):
        workflow = self.write(".github/workflows/ci.yml", "\n".join([
            "steps:",
            "  - uses: actions/checkout@v4",
            f"  - uses: actions/cache@{'c' * 40}  # v5.1.0",
            f"      uses: actions/checkout@{self.CHECKOUT}  # v7.0.1",
            "  - uses: ./.github/actions/setup-rcc",
            "  - uses: docker/login-action@v3",
            "",
        ]))
        result = github_actions.update(self.repo, self.allowlists, github=self.github)
        self.assertEqual(workflow.read_text().splitlines(), [
            "steps:",
            f"  - uses: actions/checkout@{self.CHECKOUT}  # v7.0.1",
            f"  - uses: actions/cache@{self.CACHE}  # v6.1.0",
            f"      uses: actions/checkout@{self.CHECKOUT}  # v7.0.1",
            "  - uses: ./.github/actions/setup-rcc",
            "  - uses: docker/login-action@v3",
        ])
        self.assertEqual([(item["before"], item["after"]) for item in result.changes], [("v4", "v7.0.1"), ("v5.1.0", "v6.1.0")])
        self.assertIn("docker/login-action", " ".join(result.warnings))
        self.assertIn("v7.0.0", " ".join(result.notes))

    def test_current_pins_are_left_alone(self):
        workflow = self.write(".github/workflows/ci.yml", f"- uses: actions/checkout@{self.CHECKOUT}  # v7.0.1\n")
        result = github_actions.update(self.repo, self.allowlists, github=self.github)
        self.assertFalse(result.updated)
        self.assertEqual(workflow.read_text(), f"- uses: actions/checkout@{self.CHECKOUT}  # v7.0.1\n")


class PythonPackagesTests(PhaseCase):
    URL = "https://pypi.org/pypi/robocorp-tasks/json"

    def setUp(self):
        super().setUp()
        self.conda = self.write("conda.yaml", "    - pip:\n        - robocorp-tasks==4.1.1\n")
        self.allow("python_packages.json", {"packages": {"robocorp-tasks": {"max_major": 4, "targets": ["conda.yaml"]}}})

    def client(self, releases):
        return FakeGitHub(texts={self.URL: json.dumps({"releases": releases})})

    def test_moves_to_newest_stable_unyanked_release_within_the_cap(self):
        releases = {"4.1.1": [{}], "4.2.0": [{}], "4.3.0": [{"yanked": True}], "4.4.0rc1": [{}], "5.0.0": [{}]}
        result = python_packages.update(self.repo, self.allowlists, client=self.client(releases))
        self.assertEqual(self.conda.read_text(), "    - pip:\n        - robocorp-tasks==4.2.0 # https://pypi.org/project/robocorp-tasks\n")
        self.assertEqual(result.changed_files, ["conda.yaml"])

    def test_repairs_link_without_a_version_change_once_and_keeps_notes(self):
        self.conda.write_text("    - pip:\n        - robocorp-tasks==4.1.1 # keep this note\n")
        client = self.client({"4.1.1": [{}]})
        result = python_packages.update(self.repo, self.allowlists, client=client)
        self.assertEqual(result.changed_files, ["conda.yaml"])
        self.assertEqual(result.changes, [])
        body = render_pr_body([result])
        self.assertIn("Refreshed the PyPI link for robocorp-tasks", body)
        self.assertNotIn("| Area |", body)
        self.assertIn("4.1.1 # https://pypi.org/project/robocorp-tasks  keep this note\n", self.conda.read_text())
        self.assertFalse(python_packages.update(self.repo, self.allowlists, client=client).updated)

    def test_replaces_stale_url_with_canonical_project_name(self):
        self.allow("python_packages.json", {"packages": {"gitpython": {"max_major": None, "targets": ["conda.yaml"]}}})
        self.conda.write_text("  - gitpython==3.2.1 # https://pypi.org/project/gitpython/3.2.1/\n")
        metadata = {"info": {"name": "GitPython"}, "releases": {"3.2.1": [{}]}}
        client = FakeGitHub(texts={"https://pypi.org/pypi/gitpython/json": json.dumps(metadata)})
        python_packages.update(self.repo, self.allowlists, client=client)
        self.assertEqual(self.conda.read_text(), "  - gitpython==3.2.1 # https://pypi.org/project/GitPython\n")

    def test_uv_is_an_ordinary_top_level_pin(self):
        self.allow("python_packages.json", {"packages": {"uv": {"max_major": None, "targets": ["conda.yaml"]}}})
        self.conda.write_text("dependencies:\n  - python=3.13.11\n  - uv==0.13.13\n")
        client = FakeGitHub(texts={"https://pypi.org/pypi/uv/json": json.dumps({"releases": {"0.14.0": [{}]}})})
        python_packages.update(self.repo, self.allowlists, client=client)
        self.assertEqual(self.conda.read_text(), "dependencies:\n  - python=3.13.11\n  - uv==0.14.0 # https://pypi.org/project/uv\n")


class PipPinDowngradeTests(PhaseCase):
    URL = "https://pypi.org/pypi/robocorp-tasks/json"

    def test_never_downgrades(self):
        original = "        - robocorp-tasks==4.1.1 # https://pypi.org/project/robocorp-tasks\n"
        conda = self.write("conda.yaml", original)
        self.allow("python_packages.json", {"packages": {"robocorp-tasks": {"max_major": None, "targets": ["conda.yaml"]}}})
        client = FakeGitHub(texts={self.URL: json.dumps({"releases": {"4.0.0": [{}]}})})
        self.assertFalse(python_packages.update(self.repo, self.allowlists, client=client).updated)
        self.assertEqual(conda.read_text(), original)


class ReportTests(PhaseCase):
    def test_failed_phase_is_isolated_and_reported(self):
        def ok(repo_root, allowlists):
            result = PhaseResult("ok", "OK phase")
            result.touched("rcc.env")
            result.change("rcc", "18.20.0", "18.21.0", "https://example")
            return result

        def broken(repo_root, allowlists):
            raise MaintenanceError("upstream unreachable")

        results = run_phases(self.repo, self.allowlists, (("broken", "Broken", broken), ("ok", "OK phase", ok)))
        self.assertEqual(results[0].errors, ["upstream unreachable"])
        self.assertTrue(results[1].updated)
        report = to_report(results)
        self.assertEqual((report["updated"], report["errors"]), (True, 1))
        body = render_pr_body(results)
        self.assertIn("| OK phase | rcc | `18.20.0` | [18.21.0](https://example) |", body)
        self.assertIn("❌ upstream unreachable", body)


class GitHubClientTests(unittest.TestCase):
    @unittest.mock.patch.dict(os.environ, {"GITHUB_TOKEN": "", "GH_TOKEN": ""})
    @unittest.mock.patch("shutil.which", return_value="/stub/gh")
    @unittest.mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, "saved-login\n", ""))
    def test_saved_login_only_used_for_github_api_requests(self, gh, which):
        runner = unittest.mock.Mock(return_value=subprocess.CompletedProcess([], 0, "[]", ""))
        client = GitHub(runner=runner)
        client.text("https://api.github.com.example.org/file")
        gh.assert_not_called()
        self.assertEqual(runner.call_args.kwargs["input"], "")
        client.api("/repos/example/releases")
        client.api("/repos/example/releases?page=2")
        gh.assert_called_once()
        self.assertEqual(gh.call_args.args[0], ["/stub/gh", "auth", "token", "--hostname", "github.com"])
        self.assertEqual(runner.call_args.kwargs["input"], "Authorization: Bearer saved-login\n")
        self.assertNotIn("saved-login", " ".join(runner.call_args.args[0]))

    @unittest.mock.patch.object(GitHub, "_gh_cli_token")
    def test_environment_tokens_take_precedence_and_empty_override_stays_anonymous(self, gh):
        runner = unittest.mock.Mock(return_value=subprocess.CompletedProcess([], 0, "[]", ""))
        for token, primary, expected in [(None, "primary", "primary"), (None, "", "secondary"), ("", "primary", "")]:
            with self.subTest(token=token, primary=primary), unittest.mock.patch.dict(
                os.environ, {"GITHUB_TOKEN": primary, "GH_TOKEN": "secondary"}
            ):
                GitHub(runner=runner, token=token).api("/repos/example/releases")
                self.assertEqual(runner.call_args.kwargs["input"], f"Authorization: Bearer {expected}\n" if expected else "")
        gh.assert_not_called()

    def test_stable_releases_reads_every_page(self):
        pages = {1: [release(f"v1.0.{n}") for n in range(100)], 2: [release("v0.9.0"), release("v2.0.0-rc", prerelease=True)]}
        urls = []

        def runner(args, **kwargs):
            urls.append(args[-1])
            page = int(args[-1].rsplit("page=", 1)[1])
            return subprocess.CompletedProcess(args, 0, json.dumps(pages[page]), "")

        tags = [item["tag_name"] for item in GitHub(runner=runner, token="").stable_releases("example/repo")]
        self.assertEqual(len(urls), 2)
        self.assertEqual((len(tags), tags[-1]), (101, "v0.9.0"))

    def test_token_is_sent_on_stdin_and_only_to_the_api(self):
        calls = []

        def runner(args, **kwargs):
            calls.append((args, kwargs.get("input", "")))
            return subprocess.CompletedProcess(args, 0, "[]", "")

        client = GitHub(runner=runner, token="synthetic-token")
        client.api("/repos/example/releases")
        client.text("https://pypi.org/pypi/example/json")
        (api_args, api_input), (text_args, text_input) = calls
        self.assertNotIn("synthetic-token", " ".join(api_args))
        self.assertIn("synthetic-token", api_input)
        self.assertNotIn("@-", text_args)
        self.assertEqual(text_input, "")


if __name__ == "__main__":
    unittest.main()
