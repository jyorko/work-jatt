"""Run the task with isolated HOME and upstream/systemd command boundaries."""

import fcntl
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]

GUARD = r'''
set -E
command() {
    if [[ "$1" == -v && ( "$2" == python3 || "$2" == python3.13 ) ]]; then
        [[ "$2" == "${TEST_PYTHON:-python3}" ]]
    elif [[ "$1" == -v && "$2" == gh ]]; then
        echo /home/linuxbrew/.linuxbrew/bin/gh
    else
        builtin command "$@"
    fi
}
id() { case "$1" in -un) echo "${TEST_USER:-vscode}";; -u) echo "${TEST_UID:-1000}";; esac; }
systemd-detect-virt() {
    if [[ "${TEST_CONTAINER:-docker}" == none ]]; then echo none; return 1; fi
    echo "${TEST_CONTAINER:-docker}"
}
cat() { if [[ "$1" == /proc/1/comm ]]; then echo "${TEST_INIT:-systemd}"; else command cat "$@"; fi; }
loginctl() {
    printf 'loginctl %s\n' "$*" >> "$CALL_LOG"
    if [[ -f "$TMPDIR/linger-enabled" ]]; then echo yes; else echo "${TEST_LINGER:-yes}"; fi
}
sudo() {
    printf 'sudo %s\n' "$*" >> "$CALL_LOG"
    [[ "${TEST_SUDO:-healthy}" == healthy ]] || return 1
    touch "$TMPDIR/linger-enabled"
}
busctl() { [[ "${TEST_BUS:-healthy}" == healthy ]]; }
systemctl() {
    printf 'systemctl %s\n' "$*" >> "$CALL_LOG"
    case "$*" in
        *--property=MainPID*) echo "${TEST_MAINPID:-4321}";;
        is-system-running) echo "${TEST_STATE:-running}";;
        *is-active*sh.brew.t3code-cli-main.service) [[ "${TEST_LEGACY:-no}" == yes ]];;
        *is-active*t3code.service) [[ "${TEST_ACTIVE:-yes}" == yes ]];;
        *is-active*) [[ "${TEST_MANAGER:-healthy}" == healthy ]];;
    esac
}
curl() {
    printf 'curl %s\n' "$*" >> "$CALL_LOG"
    [[ "${TEST_DOWNLOAD:-healthy}" == healthy ]] || return 1
    local fixture="$FAKE_INSTALLER"
    [[ "${*: -1}" != https://claude.ai/install.sh ]] || fixture="$FAKE_CLAUDE_INSTALLER"
    while (( $# )); do
        if [[ "$1" == --output ]]; then cp "$fixture" "$2"; return; fi
        shift
    done
    return 1
}
python3() {
    if [[ "${1:-}" == */ensure-agent-workflows.py ]]; then
        printf 'provider plugins setup\n' >> "$CALL_LOG"
    else
        /usr/bin/env python3 "$@"
    fi
}
python3.13() { python3 "$@"; }
sleep() { SECONDS=$((SECONDS + 1)); }
gh() {
    printf 'gh %s\n' "$*" >> "$CALL_LOG"
    [[ "$1 $2" == "auth token" && -n "${GH_TOKEN:-}${GITHUB_TOKEN:-}" ]]
}
git() { printf 'git %s\n' "$*" >> "$CALL_LOG"; return 0; }

'''
CLAUDE_INSTALLER = r'''#!/bin/bash
set -eu
printf 'claude installer %s\n' "$*" >> "$CALL_LOG"
mkdir -p "$HOME/.local/bin"
command cat > "$HOME/.local/bin/claude" <<'CLI'
#!/bin/bash
printf 'claude %s\n' "$*" >> "$CALL_LOG"
[[ "$1" == --version ]]
CLI
chmod +x "$HOME/.local/bin/claude"
'''

CLI = r'''#!/bin/bash
printf 't3 %s\n' "$*" >> "$CALL_LOG"
[[ "${TEST_START:-healthy}" == healthy ]]
'''
INSTALLER = r'''#!/bin/sh
set -eu
printf 'installer channel=%s\n' "$T3CODE_CHANNEL" >> "$CALL_LOG"
mkdir -p "$T3CODE_INSTALL_BIN_DIR"
cp "$FAKE_T3" "$T3CODE_INSTALL_BIN_DIR/t3"
chmod +x "$T3CODE_INSTALL_BIN_DIR/t3"
'''


class TaskTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.home = self.directory / "home"
        self.home.mkdir()
        self.bus = socket.socket(socket.AF_UNIX)
        self.addCleanup(self.bus.close)
        self.bus.bind(str(self.directory / "bus"))
        self.guard = self.directory / "guard.sh"
        self.guard.write_text(GUARD)
        self.cli = self.directory / "t3"
        self.cli.write_text(CLI)
        self.cli.chmod(0o755)
        self.installer = self.directory / "installer"
        self.installer.write_text(INSTALLER)
        self.claude_installer = self.directory / "claude-installer"
        self.claude_installer.write_text(CLAUDE_INSTALLER)
        self.log = self.directory / "calls"
        self.linger_marker = self.directory / "config/t3code/host-lingering-enabled"

    def run_task(self, args=(), **overrides):
        environment = dict(os.environ, HOME=str(self.home), XDG_RUNTIME_DIR=str(self.directory),
                           T3CODE_HOME=str(self.home / ".t3"), T3CODE_CHANNEL="nightly",
                           BASH_ENV=str(self.guard), CALL_LOG=str(self.log),
                           FAKE_T3=str(self.cli), FAKE_INSTALLER=str(self.installer),
                           FAKE_CLAUDE_INSTALLER=str(self.claude_installer),
                           TMPDIR=str(self.directory))
        environment["XDG_CONFIG_HOME"] = str(self.directory / "config")
        for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN",
                     "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK", "ANTHROPIC_BEDROCK_BASE_URL"):
            environment.pop(name, None)
        for name in ("AWS_BEARER_TOKEN_BEDROCK", "AWS_REGION", "AWS_DEFAULT_REGION", "GH_TOKEN", "GITHUB_TOKEN"):
            environment.pop(name, None)
        environment.update(overrides)
        result = subprocess.run(["/bin/bash", str(ROOT / ".vscode/install-t3-service.sh"), *args],
                                env=environment, text=True, capture_output=True, timeout=5)
        calls = self.log.read_text().splitlines() if self.log.exists() else []
        return result, calls

    def test_task_is_a_finite_manual_process(self):
        tasks = json.loads((ROOT / ".vscode/tasks.json").read_text())["tasks"]
        task = next(task for task in tasks if task["label"] == "T3: Install and start service")
        self.assertEqual(task["type"], "process")
        self.assertEqual(task["command"], "/bin/bash")
        self.assertEqual(task["args"], ["${workspaceFolder}/.vscode/install-t3-service.sh"])
        self.assertEqual(task["problemMatcher"], [])
        self.assertEqual(task["runOptions"].get("instanceLimit"), 1)
        self.assertNotIn("runOn", task["runOptions"])
        self.assertFalse(task.get("isBackground", False))

    def test_uninstall_task_is_a_manual_process(self):
        config = json.loads((ROOT / ".vscode/tasks.json").read_text())
        task = next(task for task in config["tasks"] if task["label"] == "T3: Stop and uninstall service")
        self.assertEqual(task["type"], "process")
        self.assertEqual(task["command"], "/bin/bash")
        self.assertEqual(task["args"], ["${workspaceFolder}/.vscode/uninstall-t3-service.sh",
                                        "${input:t3UninstallData}", "${input:t3UninstallConfirm}"])
        self.assertEqual(task["problemMatcher"], [])
        self.assertNotIn("runOn", task["runOptions"])
        self.assertFalse(task.get("isBackground", False))
        inputs = {item["id"]: item for item in config["inputs"]}
        self.assertEqual({item["value"] for item in inputs["t3UninstallData"]["options"]},
                         {"--keep-data", "--delete-data"})
        self.assertEqual(inputs["t3UninstallConfirm"]["default"], "--cancel")
        self.assertEqual({item["value"] for item in inputs["t3UninstallConfirm"]["options"]},
                         {"--cancel", "--confirm"})

    def test_fresh_official_install_starts_native_service_and_persists_telemetry(self):
        result, calls = self.run_task()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(any("https://t3.codes/install.sh" in call for call in calls))
        self.assertIn("installer channel=nightly", calls)
        self.assertTrue(any("https://claude.ai/install.sh" in call for call in calls))
        self.assertIn("claude installer latest", calls)
        self.assertLess(calls.index("claude --version"), calls.index("t3 service install"))
        self.assertIn("t3 service install", calls)
        self.assertIn("t3 service status", calls)
        settings = self.home / ".t3/service.env"
        self.assertEqual(settings.read_text(), "T3CODE_TELEMETRY_ENABLED=false\n")
        self.assertEqual(settings.stat().st_mode & 0o777, 0o600)
        self.assertIn("PASS:", result.stdout)
        self.assertFalse(list(self.directory.glob("work-jatt-t3-install.*")))

    def test_host_installs_only_t3_for_current_user(self):
        result, calls = self.run_task(TEST_CONTAINER="none", TEST_USER="localuser", GH_TOKEN="fixture")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("loginctl show-user localuser --property=Linger --value", calls)
        self.assertIn("t3 service install", calls)
        self.assertIn("active as localuser", result.stdout)
        self.assertFalse(any("claude" in call or "git config" in call for call in calls))
        self.assertFalse(self.environment_file.exists())
        self.assertFalse(self.drop_in.exists())

    def test_host_enables_lingering_before_installation(self):
        result, calls = self.run_task(TEST_CONTAINER="none", TEST_USER="localuser", TEST_LINGER="no")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLess(calls.index("sudo -A loginctl enable-linger localuser"),
                        calls.index("t3 service install"))
        self.assertTrue(self.linger_marker.is_file())

    def test_host_does_not_claim_preexisting_lingering(self):
        result, _ = self.run_task(TEST_CONTAINER="none", TEST_USER="localuser", TEST_LINGER="yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.linger_marker.exists())

    def test_host_rejects_root_and_failed_linger_before_installation(self):
        for overrides, message in [
            ({"TEST_USER": "root", "TEST_UID": "0"}, "without sudo"),
            ({"TEST_USER": "localuser", "TEST_LINGER": "no", "TEST_SUDO": "broken"},
             "Could not enable lingering"),
        ]:
            with self.subTest(overrides=overrides):
                self.log.unlink(missing_ok=True)
                result, calls = self.run_task(TEST_CONTAINER="none", **overrides)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
                self.assertFalse(any(call.startswith(("curl ", "t3 ", "installer ")) for call in calls))

    def test_existing_install_and_settings_are_retained_across_runs(self):
        result, _ = self.run_task()
        self.assertEqual(result.returncode, 0, result.stderr)
        settings = self.home / ".t3/service.env"
        settings.write_text("# custom\nT3CODE_TELEMETRY_ENABLED=true\nT3CODE_PORT=4000\n")
        expected = settings.read_bytes()
        self.log.unlink()
        result, calls = self.run_task()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(call.startswith(("installer ", "curl ")) for call in calls))
        self.assertFalse(any("restart" in call or "stop" in call for call in calls))
        self.assertEqual(settings.read_bytes(), expected)

    def test_image_python_fallback(self):
        result, _ = self.run_task(TEST_PYTHON="python3.13")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_missing_python_fails_before_download(self):
        result, calls = self.run_task(TEST_PYTHON="missing")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Missing python3 or python3.13", result.stderr)
        self.assertFalse(any(call.startswith("curl ") for call in calls))

    def test_explicit_new_install_channel_is_passed_to_official_installer(self):
        result, calls = self.run_task(T3CODE_CHANNEL="stable")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("installer channel=stable", calls)

    def test_user_cli_link_to_retired_formula_is_rejected(self):
        retired = self.directory / "Cellar/t3code-cli-main/1/bin/t3"
        retired.parent.mkdir(parents=True)
        retired.write_text(CLI)
        retired.chmod(0o755)
        launcher = self.home / ".local/bin/t3"
        launcher.parent.mkdir(parents=True)
        launcher.symlink_to(retired)
        result, calls = self.run_task()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("still points to the retired Homebrew", result.stderr)
        self.assertFalse(any(call.startswith(("curl ", "t3 ")) for call in calls))
        self.assertEqual(launcher.resolve(), retired)

    def test_custom_t3_home_is_used_without_losing_existing_configuration(self):
        home = self.directory / "custom-t3"
        home.mkdir()
        settings = home / "service.env"
        settings.write_text("T3CODE_PORT=4000")
        result, _ = self.run_task(T3CODE_HOME=str(home))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(settings.read_text(), "T3CODE_PORT=4000\nT3CODE_TELEMETRY_ENABLED=false\n")

    def test_prerequisite_failures_happen_before_download(self):
        for overrides, message in [
            ({"TEST_INIT": "tini"}, "issues/5"),
            ({"TEST_BUS": "broken"}, "user bus"),
            ({"TEST_MANAGER": "broken"}, "user manager"),
            ({"TEST_USER": "root"}, "Dev Container as the vscode user"),
            ({"TEST_LEGACY": "yes"}, "retired Homebrew"),
        ]:
            with self.subTest(overrides=overrides):
                self.log.unlink(missing_ok=True)
                result, calls = self.run_task(**overrides)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
                self.assertFalse(any(call.startswith(("curl ", "t3 ", "installer ")) for call in calls))

    def test_missing_bus_socket_fails_before_download(self):
        (self.directory / "bus").unlink()
        result, calls = self.run_task()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("user bus is missing", result.stderr)
        self.assertFalse(any(call.startswith("curl ") for call in calls))

    def test_degraded_system_is_visible_but_required_managers_suffice(self):
        result, calls = self.run_task(TEST_STATE="degraded")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("WARNING:", result.stderr)
        self.assertIn("systemctl --failed --no-pager --plain", calls)

    def test_overlapping_setup_is_rejected(self):
        with (self.directory / "work-jatt-t3-service.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result, calls = self.run_task()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Another T3 service setup", result.stderr)
        self.assertFalse(any(call.startswith("curl ") for call in calls))

    def test_inactive_unit_is_a_bounded_failure(self):
        result, calls = self.run_task(TEST_ACTIVE="no")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("within 30 seconds", result.stderr)
        self.assertNotIn("PASS:", result.stdout)
        self.assertLessEqual(calls.count("systemctl --user is-active --quiet t3code.service"), 30)

    def test_failed_download_does_not_install_or_start(self):
        result, calls = self.run_task(TEST_DOWNLOAD="broken")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("installer channel=nightly", calls)
        self.assertNotIn("t3 service install", calls)
        self.assertFalse(list(self.directory.glob("work-jatt-t3-install.*")))

    def test_failed_upstream_service_setup_returns_diagnostics(self):
        result, calls = self.run_task(TEST_START="broken")
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(any("--property=ActiveState,SubState,Result,MainPID,ExecMainStatus,NRestarts" in call
                            for call in calls))
        self.assertNotIn("PASS:", result.stdout)

    @property
    def environment_file(self):
        return self.directory / "config/t3code/service.env"

    @property
    def service_path(self):
        return f"{self.home}/.local/bin:/home/linuxbrew/.linuxbrew/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

    @property
    def drop_in(self):
        return self.directory / "config/systemd/user/t3code.service.d/service-env.conf"

    def stored(self):
        return dict(line.split("=", 1) for line in self.environment_file.read_text().splitlines()
                    if line and not line.startswith("#"))

    def test_devsy_credentials_reach_the_unit_without_a_restart(self):
        result, calls = self.run_task(AWS_BEARER_TOKEN_BEDROCK="ABSKtest+key/123=", AWS_REGION="us-east-1",
                                      GH_TOKEN="gho_test1", GITHUB_TOKEN="ghp_test2")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.environment_file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.stored(), {"AWS_BEARER_TOKEN_BEDROCK": "ABSKtest+key/123=", "AWS_REGION": "us-east-1",
                                         "AWS_DEFAULT_REGION": "us-east-1", "GH_TOKEN": "gho_test1",
                                         "GITHUB_TOKEN": "ghp_test2"})
        self.assertEqual(self.drop_in.read_text(), f'[Service]\nEnvironment="PATH={self.service_path}"\n'
                                                  f"EnvironmentFile=-{self.environment_file}\n")
        reload = calls.index("systemctl --user daemon-reload")
        self.assertLess(reload, calls.index("t3 service install"))
        for secret in ("ABSKtest", "gho_test1", "ghp_test2"):
            self.assertNotIn(secret, result.stdout + result.stderr)
        self.assertNotIn("WARNING:", result.stderr)
        self.assertIn("NOTE: The running service lacks the current Devsy credentials", result.stdout)
        self.assertFalse(any("restart" in call or "stop" in call for call in calls))

    def test_unchanged_drop_in_skips_the_daemon_reload(self):
        self.run_task(AWS_BEARER_TOKEN_BEDROCK="ABSKtest")
        self.log.unlink()
        result, calls = self.run_task(AWS_BEARER_TOKEN_BEDROCK="ABSKtest")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("systemctl --user daemon-reload", calls)

    def test_claude_credentials_and_gateway_reach_the_service_environment(self):
        settings = {
            "ANTHROPIC_AUTH_TOKEN": "fixture-claude-token",
            "ANTHROPIC_BASE_URL": "https://gateway.example:8443/anthropic",
            "AWS_BEARER_TOKEN_BEDROCK": "fixture-bedrock-token",
        }
        result, _ = self.run_task(**settings)
        self.assertEqual(result.returncode, 0, result.stderr)
        for name, value in settings.items():
            self.assertEqual(self.stored()[name], value)
            self.assertNotIn(value, result.stdout + result.stderr)

    def test_claude_bedrock_flag_is_diagnosed_and_retained(self):
        result, _ = self.run_task(AWS_BEARER_TOKEN_BEDROCK="fixture-bedrock-token")
        self.assertIn("no CLAUDE_CODE_USE_BEDROCK setting", result.stderr)
        self.assertNotIn("CLAUDE_CODE_USE_BEDROCK", self.stored())

        result, _ = self.run_task(CLAUDE_CODE_USE_BEDROCK="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        result, _ = self.run_task()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.stored()["CLAUDE_CODE_USE_BEDROCK"], "1")
        self.assertNotIn("no CLAUDE_CODE_USE_BEDROCK setting", result.stderr)

    def test_service_with_current_credentials_needs_no_restart_note(self):
        self.run_task(AWS_BEARER_TOKEN_BEDROCK="ABSKtest", GITHUB_TOKEN="ghp_test")
        process = subprocess.Popen(["/bin/sleep", "30"], env=dict(os.environ, PATH=self.service_path, **self.stored()))
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        result, _ = self.run_task(TEST_MAINPID=str(process.pid))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("NOTE:", result.stdout)

    def test_values_missing_from_the_shell_keep_their_stored_copies(self):
        self.run_task(AWS_BEARER_TOKEN_BEDROCK="ABSKold", AWS_REGION="us-west-2")
        result, _ = self.run_task(GITHUB_TOKEN="ghp_new")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.stored(), {"AWS_BEARER_TOKEN_BEDROCK": "ABSKold", "AWS_REGION": "us-west-2",
                                         "AWS_DEFAULT_REGION": "us-west-2", "GITHUB_TOKEN": "ghp_new"})
        self.assertNotIn("WARNING:", result.stderr)
        result, _ = self.run_task(AWS_BEARER_TOKEN_BEDROCK="ABSKnew")
        self.assertEqual(self.stored()["AWS_BEARER_TOKEN_BEDROCK"], "ABSKnew")
        self.assertEqual(self.stored()["GITHUB_TOKEN"], "ghp_new")

    def test_missing_tokens_without_credentials_warn_and_still_start(self):
        result, calls = self.run_task()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("AWS_BEARER_TOKEN_BEDROCK is not set", result.stderr)
        self.assertIn("GH_TOKEN and GITHUB_TOKEN are not set", result.stderr)
        self.assertFalse(self.environment_file.exists())
        self.assertTrue(self.drop_in.exists())
        self.assertIn("needs the updated CLI PATH", result.stdout)
        self.assertNotIn("lacks the current Devsy credentials", result.stdout)
        self.assertIn("t3 service install", calls)

    def test_missing_github_token_warns_but_keeps_bedrock(self):
        result, _ = self.run_task(AWS_BEARER_TOKEN_BEDROCK="ABSKtest")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("GH_TOKEN and GITHUB_TOKEN are not set", result.stderr)
        self.assertNotIn("AWS_BEARER_TOKEN_BEDROCK is not set", result.stderr)
        self.assertEqual(self.stored()["AWS_BEARER_TOKEN_BEDROCK"], "ABSKtest")

    def test_authenticated_gh_answers_github_git_credentials_before_start(self):
        result, calls = self.run_task(GH_TOKEN="gho_test1")
        self.assertEqual(result.returncode, 0, result.stderr)
        auth_check = calls.index("gh auth token --hostname github.com")
        helper_write = calls.index(
            "git config --global --add credential.https://github.com.helper !/home/linuxbrew/.linuxbrew/bin/gh auth git-credential"
        )
        self.assertLess(auth_check, helper_write)
        self.assertLess(helper_write, calls.index("t3 service install"))
        self.assertFalse(any("gho_test1" in call for call in calls))
        self.assertNotIn("gho_test1", result.stdout + result.stderr)

    def test_stored_github_token_configures_git_from_a_shell_without_it(self):
        self.run_task(GITHUB_TOKEN="ghp_stored")
        result, calls = self.run_task()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("gh auth token --hostname github.com", calls)
        self.assertTrue(any("git config --global --add credential.https://github.com.helper" in call
                            for call in calls))
        self.assertNotIn("ghp_stored", result.stdout + result.stderr)

    def test_unauthenticated_gh_leaves_git_alone_and_still_starts(self):
        result, calls = self.run_task()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Next: gh auth login", result.stderr)
        self.assertNotIn("git config --global --replace-all credential.https://github.com.helper ''", calls)
        self.assertIn("t3 service install", calls)

    def test_unsafe_token_fails_before_start_without_writing(self):
        for name in ("AWS_BEARER_TOKEN_BEDROCK", "GITHUB_TOKEN"):
            with self.subTest(name=name):
                self.log.unlink(missing_ok=True)
                result, calls = self.run_task(**{name: "bad value\nX=1"})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"{name} has characters", result.stderr)
                self.assertNotIn("bad value", result.stderr)
                self.assertFalse(self.environment_file.exists())
                self.assertNotIn("t3 service install", calls)


UNINSTALL_GUARD = r'''
id() { case "$1" in -u) echo 1000;; -un) echo "${TEST_USER:-localuser}";; esac; }
systemd-detect-virt() {
    if [[ "${TEST_CONTAINER:-none}" == none ]]; then echo none; return 1; fi
    echo "${TEST_CONTAINER}"
}
systemctl() {
    printf 'systemctl %s\n' "$*" >> "$CALL_LOG"
    case "$*" in
        *--property=Environment*) echo "T3CODE_HOME=${SERVICE_HOME:-$HOME/.t3}";;
        *--property=ActiveState*)
            if [[ -f "$TEST_DIR/uninstalled" ]]; then echo inactive; else echo active; fi;;
        *--property=LoadState*) echo loaded;;
    esac
}
sudo() {
    printf 'sudo %s\n' "$*" >> "$CALL_LOG"
    [[ "${TEST_SUDO:-healthy}" == healthy ]]
}
'''


class HostUninstallTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.home = self.directory / "home"
        self.home.mkdir()
        self.data = self.home / ".t3"
        self.data.mkdir()
        (self.data / "worktrees").mkdir()
        (self.data / "worktrees" / "data").write_text("fixture")
        (self.data / "runtime").mkdir()
        (self.data / "runtime" / "t3").write_text("fixture")
        self.cli = self.home / ".local/bin/t3"
        self.cli.parent.mkdir(parents=True)
        self.cli.write_text(
            '#!/bin/bash\nprintf "t3 %s\\n" "$*" >> "$CALL_LOG"\n'
            '[[ "${TEST_UNINSTALL:-healthy}" == healthy ]] || exit 1\n'
            'touch "$TEST_DIR/uninstalled"\n'
        )
        self.cli.chmod(0o755)
        self.config = self.home / ".config"
        self.credentials = self.config / "t3code/service.env"
        self.credentials.parent.mkdir(parents=True)
        self.credentials.write_text("fixture")
        self.drop_in = self.config / "systemd/user/t3code.service.d/service-env.conf"
        self.drop_in.parent.mkdir(parents=True)
        self.drop_in.write_text("fixture")
        self.linger_marker = self.config / "t3code/host-lingering-enabled"
        self.unrelated = self.home / "keep"
        self.unrelated.write_text("fixture")
        self.guard = self.directory / "guard"
        self.guard.write_text(UNINSTALL_GUARD)
        self.log = self.directory / "calls"

    def run_uninstall(self, args=("--delete-data", "--confirm"), **overrides):
        environment = dict(os.environ, HOME=str(self.home), XDG_CONFIG_HOME=str(self.config),
                           XDG_RUNTIME_DIR=str(self.directory), T3CODE_HOME=str(self.data),
                           BASH_ENV=str(self.guard), CALL_LOG=str(self.log), TEST_DIR=str(self.directory))
        environment.update(overrides)
        result = subprocess.run(
            ["/bin/bash", str(ROOT / ".vscode/uninstall-t3-service.sh"), *args],
            env=environment, text=True, capture_output=True, timeout=5,
        )
        calls = self.log.read_text().splitlines() if self.log.exists() else []
        return result, calls

    def test_uninstall_removes_t3_and_disables_lingering(self):
        self.linger_marker.write_text("enabled by Work-JATT T3 setup\n")
        result, calls = self.run_uninstall()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.data.exists())
        self.assertFalse(self.cli.exists())
        self.assertFalse(self.credentials.exists())
        self.assertFalse(self.drop_in.exists())
        self.assertFalse(self.linger_marker.exists())
        self.assertTrue(self.unrelated.exists())
        self.assertLess(calls.index("t3 service uninstall"), calls.index("sudo -A loginctl disable-linger localuser"))

    def test_uninstall_cancels_without_explicit_confirmation(self):
        for args in ((), ("--delete-data",), ("--delete-data", "--cancel"), ("--delete-data", "yes")):
            with self.subTest(args=args):
                result, calls = self.run_uninstall(args=args)
                self.assertTrue(result.returncode != 0 or "--cancel" in args)
                self.assertIn("no data was removed", (result.stdout + result.stderr).lower())
                self.assertTrue(self.data.exists())
                self.assertTrue(self.cli.exists())
                self.assertTrue(self.credentials.exists())
                self.assertFalse(any(call.startswith(("sudo ", "t3 ")) for call in calls))

    def test_uninstall_can_keep_data_and_credentials(self):
        self.linger_marker.write_text("enabled by Work-JATT T3 setup\n")
        result, calls = self.run_uninstall(args=("--keep-data", "--confirm"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.data / "worktrees" / "data").exists())
        self.assertFalse((self.data / "runtime").exists())
        self.assertTrue(self.credentials.exists())
        self.assertFalse(self.cli.exists())
        self.assertFalse(self.drop_in.exists())
        self.assertFalse(self.linger_marker.exists())
        self.assertIn("t3 service uninstall", calls)
        self.assertIn("sudo -A loginctl disable-linger localuser", calls)
        self.assertIn("were retained", result.stdout)

    def test_failed_uninstall_preserves_data(self):
        result, calls = self.run_uninstall(TEST_UNINSTALL="broken")
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(self.data.exists())
        self.assertTrue(self.cli.exists())
        self.assertNotIn("sudo -A loginctl disable-linger localuser", calls)

    def test_container_uninstall_preserves_lingering(self):
        result, calls = self.run_uninstall(TEST_CONTAINER="docker", TEST_USER="vscode")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.data.exists())
        self.assertFalse(any(call.startswith("sudo ") for call in calls))
        self.assertIn("lingering remains enabled", result.stdout)

    def test_host_uninstall_preserves_preexisting_lingering(self):
        result, calls = self.run_uninstall()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any("disable-linger" in call for call in calls))
        self.assertIn("Host lingering was not enabled by this setup and will be preserved.", result.stdout)
        self.assertFalse(self.linger_marker.exists())
        self.assertTrue(self.unrelated.exists())

    def test_custom_service_data_is_not_removed(self):
        result, calls = self.run_uninstall(SERVICE_HOME=str(self.home))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("custom T3CODE_HOME", result.stderr)
        self.assertTrue(self.data.exists())
        self.assertFalse(any(call.startswith("sudo ") for call in calls))


if __name__ == "__main__":
    unittest.main()
