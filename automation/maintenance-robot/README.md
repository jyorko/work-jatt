# Work-JATT maintenance robot

An RCC robot that keeps Work-JATT's pinned dependencies current and proposes
every change as one reviewed pull request. It replaces the old
`.vscode/update-josh-room.sh` updater.

## What it updates

Each phase is allowlist-driven: a file, action, or package not named under
`allowlists/` is left alone. A phase that fails keeps its files untouched and
the other phases still run.

| Phase | Allowlist | Edits | Verification before the edit |
|---|---|---|---|
| joshyorko/plugins pin | `plugins_pin.json` | `.devcontainer/plugins.lock`, the pin in `README.md` | Runs `ensure_checkout` and `staged_luna_files` from the devcontainer setup script on upstream `main`. The official installer must stage the workflow sources, policy, skill and V3 and legacy definitions. Live registration is checked separately on the service host. |
| backnotprop/pstack pin | `pstack_pin.json` | `.devcontainer/pstack.lock` | Checks the newest `main` commit in a temporary checkout with the setup script's pstack manifest and required file checks |
| Josh Room VSIX | `josh_room.json` | `.devcontainer/josh-room.env` | Newest stable `vX.Y.Z-standalone-vsix` release; checksum from its `SHA256SUMS`, cross-checked against GitHub's asset digest; VSIX downloaded and verified by `.devcontainer/scripts/stage-josh-room.sh` |
| RCC release | `rcc.json` | `rcc.env` | Newest stable `joshyorko/rcc` release (`max_major: null` means no cap); checksum is GitHub's SHA-256 asset digest |
| GitHub Actions | `github_actions.json` | `.github/workflows/*.yml`, `.github/actions/*/action.yml` | Newest stable release within `max_major`, pinned as `owner/repo@<commit>  # <tag>` |
| Python packages | `python_packages.json` | this robot's `conda.yaml` PyPI pins | Newest stable, unyanked PyPI release within `max_major` (`null` means no cap) |

The two Git pins track their upstream branches. Review the commit comparisons
in the PR before merging. Release phases skip downgrades, drafts, and prereleases.

RCC uses uv-native mode with `python` and `uv` as top-level dependencies and
no Conda channels. The Python packages phase updates the uv version along
with the PyPI packages. It adds or repairs the inline PyPI project link for
each allowlisted package, even when its version is current. RCC verifies
and caches uv when building the environment.

`conda.yaml` is the robot's environment source of truth. `robot.yaml` lists
top-level `environment_*_freeze.yaml` files ahead of it, but they are ignored
by Git and must not be committed: RCC would prefer the freeze and keep its old
transitive pins after the robot bumps `conda.yaml`. RCC writes a fresh freeze
to `output/` on every run for reference.

`rcc.env` at the repository root is the only place the RCC version and
checksum live. `.github/actions/setup-rcc` installs or reuses that exact binary
and checks both its checksum and its reported version. Do not copy RCC
version literals into workflows.

## Logging

`robocorp.tasks` auto-logs project code (calls, arguments, and local variables)
into `output/log.html`. `pyproject.toml` excludes the GitHub client and
`subprocess` so the saved login stays out of the log. The `maintenance` task also marks
`token`, `authorization`, and `secret` as sensitive variable names and hides
the `GITHUB_TOKEN`/`GH_TOKEN` values.

[Actions Robot Utils](https://github.com/joshyorko/actions/tree/community/robot-utils)
reports each phase as it finishes through `ProgressTracker` and `RobotLog`.
The RCC console and the existing Robocorp Log report show the same checkpoints.

## Certificates

`robocorp.tasks` loads `truststore` to use the operating system's certificates
for Python HTTPS requests. The phases also use `curl` and `git`, which already
use the system store.

## Local commands

Run these commands from the repository root. Use a dedicated Holotree space
so another robot using RCC's default `user` space cannot replace the Python
environment while maintenance is running.

```bash
rcc run --space work-jatt-maintenance -r automation/maintenance-robot/robot.yaml -t unit-tests --silent
rcc run --space work-jatt-maintenance -r automation/maintenance-robot/robot.yaml -t maintenance --silent
git diff
```

`maintenance` edits the working tree and writes `output/maintenance_report.json`,
`output/maintenance_pr_body.md`, and `output/log.html`; it does not commit or
push. For GitHub API requests the robot tries `GITHUB_TOKEN`, then `GH_TOKEN`,
then the saved login from `gh auth token --hostname github.com`. Without a
token it uses GitHub's anonymous limit of 60 requests per hour.

Unit tests use synthetic releases and need no network. The two
`test_tasks.py` checks need `robocorp-log` and skip on host Python.

## CI

`.github/workflows/rcc-maintenance.yml` runs only on manual dispatch (Actions tab
or `gh workflow run rcc-maintenance.yml`):

1. Installs RCC from `rcc.env`, caches `ROBOCORP_HOME`, and runs `unit-tests`.
2. Runs `maintenance`. A failed phase does not stop the run.
3. Installs the candidate RCC from the updated `rcc.env` and runs `unit-tests`
   again, rebuilding the robot from its updated `conda.yaml`. If that fails,
   no PR is opened.
4. Uploads the report and opens or updates one PR on `maintenance/automated`,
   then fails the job if any phase failed.

The PR step needs a token:

- **`MAINTENANCE_TOKEN`** (recommended): a fine-grained token on this
  repository with Contents, Pull requests, and Workflows write access. It is
  required to push GitHub Actions pin updates under `.github/`, and its PRs
  trigger other workflows.
- Without it, the workflow falls back to `GITHUB_TOKEN`. That works only after
  enabling **Settings > Actions > General > Allow GitHub Actions to create and
  approve pull requests**, and `.github/` changes are held back with a note in
  the PR body.
