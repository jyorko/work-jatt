# Work Jatt

## Start the T3 service

The devcontainer uses the tested `wolfi-systemd` image. T3 starts only through
the manual VS Code task, not during container bootstrap.

On a Linux host or inside the attached container, choose **Tasks: Run Task →
T3: Install and start service**. The task detects its environment and installs
the official T3 CLI from `https://t3.codes/install.sh` when `~/.local/bin/t3`
is missing, then runs `t3 service install` and `t3 service status` as the
current user. Upstream manages runtime installation, service repair, and
readiness checks. Repeated runs retain the installed CLI version.
Fresh installs default to the official nightly channel. For a new stable
installation, run `T3CODE_CHANNEL=stable bash .vscode/install-t3-service.sh`.

Alternatively, run `bash .vscode/install-t3-service.sh` as your normal user,
without `sudo`. Host setup requires systemd and an active user manager. When
host lingering is disabled, setup enables it through `SUDO_ASKPASS` and records
that change so uninstall can reverse only the change it made. Host mode does not
install Claude Code, configure provider plugins, copy Devsy credentials, or
modify Git configuration.

To uninstall, choose **Tasks: Run Task → T3: Stop and uninstall service**, then
select whether to keep or delete T3 data and confirm. Alternatively, run
`bash .vscode/uninstall-t3-service.sh --keep-data --confirm` or
`bash .vscode/uninstall-t3-service.sh --delete-data --confirm`.
Deletion removes the default `~/.t3` data, including worktrees and settings, and
service credentials. Keeping data retains settings and credentials while removing
the service runtime. Host uninstall disables lingering only when this setup
enabled it; pre-existing lingering is preserved. Container lingering remains
enabled for the Dev Container runtime. Uninstall refuses custom T3 data paths.

Dev Container setup installs native Claude Code alongside Codex. It installs
the latest Claude Code into `~/.local/bin/claude` if needed and keeps an
existing native install. The T3 service task uses the same installer as a fallback.
For browser-based sign-in, run `~/.local/bin/claude auth login` inside Work JATT
as `vscode`. If you inject Claude credentials through Devsy, run the install
task from that session to pass them to the service.
The T3 systemd drop-in puts `~/.local/bin` before Homebrew on the service PATH.
If T3 is already running without that PATH, the task prints the restart command.

Once the service is up, open the VS Code Command Palette:

- **T3: Add Projects** opens at the first workspace folder and shows the
  current path as you move. Choose **Add this folder**, open a subfolder,
  or use **Select subfolders** for checkboxes. **Browse elsewhere** opens
  other directories and shows available JATT shortcuts. Set `JATTS_DIR`
  to use a custom shortcut.
- **T3: Create Pairing Token** shows a new one-time token and its expiry, and
  copies it to the clipboard. Run it when you need to pair a client.
- **T3: Apply Gainwell Nightly** downloads and activates the theme using `gh`
  credentials with access to the private `jyorko/t3-gainwell-theme` repository.

The Dev Container installs the bundled Work JATT extension and checks its
version on attach.

The task preserves existing T3 data and settings. It adds
`T3CODE_TELEMETRY_ENABLED=false` to `${T3CODE_HOME:-$HOME/.t3}/service.env`
only when no telemetry setting exists. The CLI and its runtimes live in the
persistent home volume.

Codex in T3 reads its Bedrock key, and T3 its GitHub token, only from the
process environment. Devsy injects `AWS_BEARER_TOKEN_BEDROCK`, `GH_TOKEN` and
`GITHUB_TOKEN` into its sessions, but the systemd service never sees them. So
the task copies them and the AWS region into `~/.config/t3code/service.env`
(mode `0600`), and a unit drop-in loads that file. A value missing from the
task's shell keeps its stored copy. Run the task from a Devsy shell, and rerun
it after a key rotates. It doesn't restart a running service: if the service
lacks the current values, the task prints the restart command. Restarting ends
running T3 agent sessions.

The same file carries `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`,
`CLAUDE_CODE_OAUTH_TOKEN`, `ANTHROPIC_BASE_URL`, `CLAUDE_CODE_USE_BEDROCK`,
and `ANTHROPIC_BEDROCK_BASE_URL` when injected.
Claude on Bedrock needs `CLAUDE_CODE_USE_BEDROCK=1` in addition to the token
and region. If the task reports a missing flag, run
`bash .vscode/install-t3-service.sh` from the terminal where Claude works,
then restart the service after active sessions finish. The installer keeps
the captured flag across later runs.

T3 runs git with terminal prompts disabled. Devsy's global git credential
helper answers only while its SSH agent listens, so HTTPS clones of github.com
can fail with `could not read Username for 'https://github.com': terminal
prompts disabled`. The task, and each container start, run
[.devcontainer/scripts/configure-github-git.sh](.devcontainer/scripts/configure-github-git.sh).
When `gh` is authenticated for github.com (`GH_TOKEN`, `GITHUB_TOKEN` or a
`gh auth login` entry), the script adds a github.com-only helper to
`~/.gitconfig`, which reads the token when git runs. It leaves any Gist helper
and Devsy's helper for other hosts unchanged. Already-configured runs change
nothing. Without authentication the script prints `gh auth login` as the next
step and leaves git alone. The helper applies to new git processes, so the T3
service does not need a restart.

Check or manage the service inside the container as `vscode`, or on the host as your normal user:

```sh
~/.local/bin/t3 service status
~/.local/bin/t3 update
~/.local/bin/t3 service restart
~/.local/bin/t3 service uninstall
```

The task refuses to proceed while the retired Homebrew service is running or
`~/.local/bin/t3` still points to its package. Finish active work before migrating:

```sh
brew services stop t3code-cli-main
brew uninstall t3code-cli-main
bash .vscode/install-t3-service.sh
```

Remove an old `~/.local/bin/t3` symlink if it still points to the retired package.
Restarting or migrating interrupts active sessions. After container recreation,
rerun the task to repair the native service. See
[validation notes](docs/t3-service-validation.md) for the offline checks and
remaining runtime checks.

The post-start hook also checks the `vscode` user manager and bus. The pinned
Wolfi image gives `/etc/shadow` mode `000`, which can cause AppArmor to deny
PAM's account lookup and leave `user@1000.service` failed with `224/PAM`.
The hook repairs that specific root-owned file to mode `0600` (root access only)
and starts the image's user-manager setup unit when needed.

If the installer reports a missing user bus, it prints the manager's status.
Repair the runtime manually inside the attached container with:

```sh
bash .devcontainer/scripts/ensure-systemd-user-manager.sh
```

## RCC Automation and Luna Factory V1

After Codex and Claude Code are available, the container bootstrap and runtime
repair hooks register the pinned `joshyorko/plugins` marketplace and enable
RCC Automation for both providers. They also install the native Luna Factory
V1 workflow and skill. The setup reads `.devcontainer/plugins.lock`; its
current reviewed pin is `435d4d07da4210c3672b97a4c3349a6b87ef0a71`.
The shared provider setup is ported from
[upstream PR #12](https://github.com/jyorko/work-jatt/pull/12), merged at
`026e7fe6eda3742734822f96614ef39250b01d1c`; this fork deliberately invokes
the pinned installer's default V1 mode.

Run `bash .devcontainer/scripts/setup-provider-plugins.sh` to inspect or repair
the setup. It reports provider enablement, V1 files staged for T3, and live
service registration separately. `REGISTERED` means the running service
reported `luna-factory@1`. `UNVERIFIED` means no matching service report was
available. The script does not start or restart T3; enable Workflows in
Settings → Labs if the service reports it disabled. Start a fresh provider
session to discover RCC skills and the `luna-factory-t3` skill.
The upstream merge's live provider discovery and T3 registration were
unverified; static checks in this repository do not claim that live acceptance.

Run `bash .devcontainer/scripts/setup-provider-plugins.sh --rollback` to remove
only provider entries and unchanged V1 files recorded as created by Work-JATT.
Existing settings, V2 workflow files, and any modified or unowned files are
preserved.

### Keeping pins current

The [RCC Maintenance workflow](.github/workflows/rcc-maintenance.yml) runs the
[maintenance robot](automation/maintenance-robot/README.md) only when it is
dispatched manually. It updates `.devcontainer/plugins.lock` (validated with the
same checkout and Luna Factory V1 staging checks as the setup script), the
Josh Room pin, [rcc.env](rcc.env), GitHub Actions pins, and the robot's own
Python packages, then opens or refreshes one pull request on
`maintenance/automated`. Merging a plugins-pin update and rerunning the setup
script moves Codex and Claude Code to the new RCC plugin.

## Josh Room extension

This repository runs in a dev container. The lifecycle hooks in
[.devcontainer/devcontainer.json](.devcontainer/devcontainer.json) install the
Review tooling after the container is created, verify or repair the runtime each
time the container starts, and stage Josh Room before Devsy configures the IDE.
Devsy then installs the staged VSIX through its VS Code customization lifecycle.

The devcontainer uses the published Wolfi image directly, matching the working
personal setup and avoiding a Dockerless build on Kubernetes.

The post-create hook delegates to named scripts in
[.devcontainer/scripts](.devcontainer/scripts), which install the Review
dependencies and the stable Homebrew Review package, build `fuse2fs` when it is
missing, and verify the runtime. The post-start hook runs
[.devcontainer/scripts/ensure-review-runtime.sh](.devcontainer/scripts/ensure-review-runtime.sh),
which verifies the runtime and reruns the bootstrap only when required state is
missing. The bootstrap also runs
[.devcontainer/scripts/stage-josh-room.sh](.devcontainer/scripts/stage-josh-room.sh),
which downloads the pinned Josh Room VSIX from its GitHub release, verifies its
SHA-256 checksum, and stores it at
`/home/vscode/.cache/josh-room/josh-room.vsix`. The
`customizations.vscode.extensions` entry points Devsy at that stable path, so
extension installation happens only after the VS Code server is available.

Each container start also updates `~/.codex/config.toml` to use GPT-5.6 Luna
through Amazon Bedrock in `us-east-1`, with the configured reasoning and
context limits. Other Codex settings are retained.

The version and SHA-256 checksum live in
[.devcontainer/josh-room.env](.devcontainer/josh-room.env). The
[maintenance robot](automation/maintenance-robot/README.md) keeps them on the
newest stable `vX.Y.Z-standalone-vsix` release: it reads the release's
`SHA256SUMS`, downloads and verifies the VSIX with
`.devcontainer/scripts/stage-josh-room.sh`, and only then proposes the new pin
in its pull request. To pin a release by hand, edit both values in that file and
run `bash .devcontainer/scripts/stage-josh-room.sh` to verify them.

The devcontainer extension path stays the same across releases.
Staging uses the current user's `~/.cache/josh-room`; set
`JOSH_ROOM_CACHE_DIR` to override it.

The bootstrap invokes each setup script through `/bin/bash`, so the lifecycle
does not depend on executable bits being preserved by the workspace checkout.
The runtime setup installs `gh`, `apptainer`, `squashfuse`, `gocryptfs`, and `yq` via
Homebrew, and the Codex CLI via its official installer
(`curl -fsSL https://chatgpt.com/codex/install.sh | sh`, which stages the binary at
`~/.local/bin/codex`). The final check reports a clear error if a required
command is still missing. It also warns, without failing, when git has no
non-interactive github.com credentials or cannot run `git ls-remote` on the
workspace's origin with `GIT_TERMINAL_PROMPT=0`. This repository is public, so
set `GITHUB_GIT_CHECK_REPOSITORY=owner/repo` to a private repository to check
read access. The check discards git's output, so it never prints a credential.
Review is installed or upgraded from `joshyorko/tools/review`. Run
`review owner/repo` with an explicit GitHub repository scope. Review inherits
the shared OMP configuration via `REVIEW_INHERIT_OMP_CONFIG`.

Bootstrap no longer creates or updates `~/src/review`; existing checkouts and
user data are left untouched. The Homebrew prefix remains part of the image
rather than the persistent
`/home/vscode` volume, so a container rebuild may reinstall Homebrew packages.

Josh Room is not on the Visual Studio Marketplace, so the
extension is staged locally rather than referenced by a Marketplace ID. To
install or reinstall it manually after attaching to VS Code, run:

    sh .vscode/install-josh-room.sh

Run the install command inside the attached devcontainer to update its
extension, or on the host to update the host's VS Code installation. Reload
the VS Code window after installation to load the new version.

The `$schema` entry in `devcontainer.json` points to
`.vscode/devsy-devcontainer.schema.json`. The standard Dev Container schema
only accepts Marketplace extension IDs, while Devsy also accepts the staged
VSIX filesystem path used here.

## Webtop and Review runtime

From inside the Work-JATT devcontainer, run the **Omarchy: Build and start
Webtop** VS Code task when you want the desktop. See the
[Webtop setup](.devcontainer/webtop/README.md) for host requirements and port
forwarding.

Set `REVIEW_RUNTIME` in `.devcontainer/compose.yaml` to `auto`, `krun`, or
`apptainer` and recreate the workspace to apply changes. `auto` prefers
Podman/krun and allows Review to fall back to Apptainer. The default Compose
configuration maps `/dev/kvm` and enables LUNA Factory. Runtime checks report
KVM device access and Podman runtime registration.

## Harvester registry image

The **Publish Harvester image** workflow builds the Work-JATT runtime tools
into `ghcr.io/jyorko/work-jatt-prebuild`. It tags each image with its Git commit
and records the digest in the run summary. Give the Harvester Docker host pull
access to the private package, then set `WORK_JATT_IMAGE` in
`.devcontainer/webtop/.env` to the digest reference from that summary.

Devsy resolves the image from the Compose service for this workspace.
`--prebuild-repo` applies to Devsy's image build lookup and does not select
the image for Compose startup. Codespaces templates are published separately
by GitHub. Workspace hooks still prepare the user home at launch.
