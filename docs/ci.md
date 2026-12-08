<!--
SPDX-FileCopyrightText: 2026 Marek Cingel
SPDX-License-Identifier: MIT
-->

# Continuous integration

This document describes the GitHub Actions workflows of the workspace, what
each one checks, how their security is restricted, and how to reproduce
them locally. The workflows that run on pull requests and pushes run only
workspace-owned checks and never clone, build, or test a managed
repository. Only the Full integration workflow, which a maintainer starts,
checks out the pinned commits of the managed repositories and builds Core.

## Workflows

| Workflow | File | Triggers | Job (check name) | Checks |
| --- | --- | --- | --- | --- |
| PR | `.github/workflows/pr.yml` | Pull requests targeting `main`, manual dispatch | `quality` | Installs the hash-locked contributor tools, runs `pip check`, and runs every pre-commit hook on all files |
| Main | `.github/workflows/main.yml` | Pushes to `main`, manual dispatch | `smoke` | Runs the inventory check and the offline workspace tests with no contributor tools |
| Tests | `.github/workflows/tests.yml` | Pull requests targeting `main`, pushes to `main`, manual dispatch | `tests` | Runs the inventory check and the offline workspace tests on Windows, Linux, and macOS with every supported CPython release, and fails on an unexpected skip |
| Workflow analyzers | `.github/workflows/workflow-analyzers.yml` | Pull requests targeting `main`, pushes to `main`, manual dispatch | `workflow-analyzers` | Checks every workflow with actionlint, and every workflow and the Dependabot configuration with zizmor |
| Full integration | `.github/workflows/full-integration.yml` | Manual dispatch, calls from another workflow of this repository | `full-integration` | Checks out the pinned commits, runs full integration of both checkout scenarios on Linux, Windows, and macOS, with the Core smoke on Linux and Windows and checkout provenance only on macOS, and uploads the reports |

The `quality`, `smoke`, and `workflow-analyzers` jobs run on GitHub-hosted
Ubuntu 24.04 x86-64 runners with CPython 3.11, the [supported minimum](layout.md#python-support).
The `Tests` matrix is described in [test matrix](#test-matrix), and the
platforms of full integration in [full integration](#full-integration).

### PR quality

The `quality` job is the quality gate for pull requests. It runs the
[commands for continuous integration](tooling.md#commands-for-continuous-integration):

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install --require-hashes --only-binary=:all: -r requirements-dev.txt
python -m pip check
pre-commit run --all-files --show-diff-on-failure
```

Every hook is a `language: system` hook that runs a tool from the lock, so
the job downloads only the locked wheels from PyPI. A hook that modifies a
file fails the job, and `--show-diff-on-failure` prints the change it
would make. The hooks include the inventory check but not the workspace
tests. On pull requests, the [test matrix](#test-matrix) runs the tests
and the inventory check, so the required `quality` and `tests` checks
together cover everything the Main job checks.

### Main smoke

The `smoke` job is a fast check that the merged `main` still passes the
workspace's own checks. It installs nothing and runs the commands from
[running the suite](testing.md#running-the-suite):

```sh
python scripts/check_inventory.py
python -m unittest discover --start-directory tests --top-level-directory .
```

The tests create their Git repositories in a temporary directory and need
no network access. On the Linux runner, two tests are skipped as listed in
[expected skips](testing.md#expected-skips).

### Test matrix

The `Tests` workflow runs the workspace's own checks with every
[supported CPython release](layout.md#python-support) on each hosted
operating system, 15 combinations in total:

| Runner image | Architecture | CPython |
| --- | --- | --- |
| `windows-2025` | x86-64 | 3.11, 3.12, 3.13, 3.14, 3.15 |
| `ubuntu-24.04` | x86-64 | 3.11, 3.12, 3.13, 3.14, 3.15 |
| `macos-15` | arm64 | 3.11, 3.12, 3.13, 3.14, 3.15 |

Each combination is a job named `test (<runner image>, Python <version>)`.
It installs no contributor tools and runs:

```sh
python scripts/check_inventory.py
python scripts/run_tests.py --python <version>
```

- **Interpreter.** `actions/setup-python` installs the exact feature
  release, and the job fails if the runner image has no such release.
  `--python` then fails unless the interpreter is a final CPython release
  of that version, so a fallback to another Python cannot pass.
- **Recorded versions.** `scripts/run_tests.py` prints the platform, the
  Python and Git versions, and whether symbolic links can be created
  before it runs the suite with `-v` detail.
- **Git.** The runner fails if Git is missing instead of skipping the tests
  that need it. Every hosted image includes Git.
- **Skips.** The runner fails if a test is skipped for a reason that
  [expected skips](testing.md#expected-skips) does not list for the
  platform. The symbolic link tests may be skipped on Windows only when the
  account cannot create symbolic links, which the runner checks first.
- **No redundant hooks.** The matrix does not run pre-commit. Linting,
  formatting, and licensing checks do not depend on the platform and run
  once in the `quality` job.
- **All results.** `fail-fast` is off, so one failing combination does not
  cancel the others, and every combination reports its own result.

#### Runner capacity

GitHub has limited capacity for hosted macOS arm64 runners. A job that no
runner acquires is cancelled when its 15-minute time limit ends, with the
annotation *The job was not acquired by Runner of type hosted even after
multiple attempts*. The cancelled job has no steps and no log, and the
aggregate `tests` check fails, because it requires every combination to
succeed. This happened to several `macos-15` jobs on 2026-12-03, while the
same jobs passed in about one minute when a runner acquired them.

A cancelled job without steps is not a test result. Re-run the failed jobs
of the run, and record the run in the
[hosted matrix](testing.md#hosted-matrix) record only once every
combination has passed. Never make the `tests` check ignore a cancelled
combination, because a cancellation can also hide a hanging test. A job
that has steps and was cancelled by its time limit is a test failure and
must be investigated.

### Workflow analyzers

The `workflow-analyzers` job checks every `.yml` and `.yaml` file in
`.github/workflows` with two pinned analyzers, and `.github/dependabot.yml`
with zizmor:

| Tool | Version | Installation | Checks |
| --- | --- | --- | --- |
| [actionlint] | 1.7.12 | Release archive for Linux x86-64, verified against a SHA-256 hash in the workflow | Workflow syntax, expressions and their types, action inputs, job dependencies, and untrusted input in `run` scripts |
| [zizmor] | 1.33.1 | Wheel from `requirements-actions.txt`, installed with `--require-hashes` | Security issues such as template injection, credential persistence, excessive permissions, unpinned actions, dangerous triggers, and dangerous checkouts in workflows; a missing or short update cooldown and external code execution in the Dependabot configuration |

The job runs:

```sh
actionlint -shellcheck= -pyflakes=
zizmor --offline --strict-collection --collect=workflows,dependabot .
```

- **actionlint.** The optional ShellCheck and Pyflakes integrations are
  disabled, so the result does not depend on tools preinstalled on the
  runner. Every other check stays enabled. The archive is downloaded from a
  fixed release URL, and the job fails before running it if its hash differs.
- **zizmor offline.** Pull requests and manual runs use offline mode, so a
  pull request run makes no GitHub API calls and needs no token.
  `--strict-collection` fails the run when a workflow cannot be parsed.
- **zizmor online.** Pushes to `main` run zizmor without `--offline`. The
  online step receives the job's read-only `GITHUB_TOKEN` as `GH_TOKEN` and
  also runs the audits that query GitHub, such as `impostor-commit`, which
  rejects a pinned commit that is not part of the action's repository, and
  `ref-version-mismatch`, which rejects a version comment that does not
  match the pinned commit.
- **Thresholds.** zizmor fails on any finding at its default persona and
  severity. No `--exit-codes`, `--min-severity`, or `--min-confidence`
  option, configuration file, or `continue-on-error` weakens either tool.
- **Separate tools.** `requirements-actions.txt` is separate from the
  contributor lock and is not installed by the `quality` job. zizmor has no
  Python dependencies, and the file lists the hashes of every published
  wheel of the pinned release, so it installs on Linux, Windows, and macOS.

#### Suppressions

There are no suppressions. Fix a finding instead of suppressing it. If an
exception is unavoidable, use an inline `# zizmor: ignore[<rule>]` comment
on the affected line, never a configuration file or a whole-rule ignore.
Record the security rationale next to the comment and in this section, and
describe the remaining risk in the pull request.

#### Running the analyzers locally

Install zizmor into the activated contributor virtual environment, then run
it from the repository root:

```sh
python -m pip install --require-hashes --only-binary=:all: -r requirements-actions.txt
zizmor --offline --strict-collection --collect=workflows,dependabot .
```

For actionlint on Linux x86-64, run the commands of the `Install actionlint`
and `Check workflow correctness` steps in
`.github/workflows/workflow-analyzers.yml`. On other platforms, download
the archive for the platform from the same [actionlint release], compare
its SHA-256 hash with `actionlint_1.7.12_checksums.txt` from that release,
and run `actionlint -shellcheck= -pyflakes=` from the repository root. The
`.cache/` directory is ignored by Git.

#### Updating the analyzers

- **actionlint.** Review the release notes. Update the version in the
  archive URL and the SHA-256 hash in the workflow together, taking the hash
  from the release's checksums file. Never install with a mutable installer
  script or trust only a checksum downloaded in the same CI run.
- **zizmor.** Review the release notes. Update the version and replace every
  hash in `requirements-actions.txt` with the wheel hashes that the
  [PyPI JSON API] reports for the new release. Keep the installation
  binary-only and hash-checked, and review any new dependency before adding
  it. Dependabot proposes zizmor updates; review them the same way, as
  described in [Dependabot updates](tooling.md#dependabot-updates).

Run both analyzers on every workflow after an update, review new findings,
and update the versions in this document.

### Full integration

The `Full integration` workflow runs
[full integration](integration.md#full-integration) of the reviewed pins
on hosted runners. No pull request or push triggers it, so it never slows
down or blocks the pull request checks. A maintainer starts it on the
**Actions** tab or with `gh workflow run full-integration.yml`, or another
workflow of this repository calls it with `workflow_call`, for example
before a release. [Reproducing full integration](integration.md#reproducing-full-integration)
gives the local commands.

| Input | Values | Default | Meaning |
| --- | --- | --- | --- |
| `core-smoke` | `remote`, `sibling`, or `none` | `remote` | The [checkout scenario](integration.md#checkout-scenarios) of the [Core smoke](integration.md#core-smoke) on the platforms that run it, or `none` for checkout provenance only. Any other value fails every platform. |

The workspace revision is the commit of the chosen ref, and the pins are
the `integration.toml` of that commit. No input overrides a pin, so the
workflow only checks pins that were reviewed and merged, or proposed for
review in the pull request of the chosen branch.

Each platform is a job named `full integration (<runner image>)`:

| Runner image | Architecture | CPython | Core smoke | Toolchain of the smoke |
| --- | --- | --- | --- | --- |
| `ubuntu-24.04` | x86-64 | 3.11 | Yes | GCC 13, selected with `CC=gcc-13` and `CXX=g++-13`, and the CMake and default generator of the image |
| `windows-2022` | x86-64 | 3.11 | Yes | MSVC v143 for x64, with the CMake of the image and its default Visual Studio 2022 generator |
| `macos-15` | arm64 | 3.11 | No | None |

- **Smoke platforms.** The smoke runs only on configurations of Core's own
  CI: GCC 13 on Ubuntu 24.04 x64 and MSVC v143 on Windows Server 2022.
  Core's CI does not build on macOS, so the macOS job gives checkout
  provenance only, and its aggregated report records the smoke as
  `not-requested`. The Windows job therefore uses `windows-2022`, the image
  of Core's MSVC jobs, not the `windows-2025` image of the
  [test matrix](#test-matrix). The smoke report records the CMake and
  compilers that actually ran.
- **Steps.** Each job checks out the workspace revision into
  `opentlv-workspace/` in the runner's work directory and runs, with the
  minimum supported CPython:

  ```sh
  python scripts/check_inventory.py
  python scripts/checkout_pinned_siblings.py
  python scripts/run_full_integration.py --core-smoke <scenario>
  ```

- **Sibling checkouts.** [Pinned sibling checkouts](integration.md#pinned-sibling-checkouts)
  are created next to the workspace checkout, so in CI the sibling scenario
  verifies fresh checkouts of the pins, not a contributor's checkouts. The
  remote scenario and a remote smoke fetch the pins again into their own
  temporary directory.
- **Evidence after a failure.** Full integration also runs when the sibling
  checkouts failed, so that its reports record why the sibling scenario
  fails.
- **Artifacts.** The job uploads `build/integration/full/` of the workspace
  checkout as the artifact `full-integration-<runner image>` whenever full
  integration ran, also after a failure: `sibling.json`, `remote.json`, the
  report and logs of a smoke under `core-smoke/`, and `full-integration.json`
  with the workspace revision, the pins, the platform, the coverage, the
  durations, and every problem. The upload fails the job if there is no
  report. The reports follow the
  [sensitive data](integration.md#sensitive-data) rules; the job log keeps
  the absolute paths of the runner.
- **Gate.** The aggregate `full-integration` job depends on every platform
  and runs with `if: always()`. It succeeds only if every platform job
  succeeded, so a failed, cancelled, or skipped platform, a failed scenario
  or smoke, rejected evidence, or a missing report fails it. On 2026-12-08,
  [run #3] and [run #4] on a temporary branch removed the reports on
  `ubuntu-24.04` before the upload: the Ubuntu job failed at the upload
  with no artifact, Windows and macOS passed, and `full-integration`
  failed. The branch was not merged.
- **Network.** The checkouts are fetched from GitHub over HTTPS without
  credentials. Git never prompts, so a repository that is not public fails
  its checkout.
- **Concurrency.** Runs are never cancelled by another run.

A `macos-15` job can wait for a runner, as described in
[runner capacity](#runner-capacity); re-run it instead of ignoring it.

## Check names

The job names `quality`, `smoke`, `tests`, `workflow-analyzers`, and
`full-integration` are the check names that GitHub reports. Keep them stable: renaming a job changes the check name and
breaks any ruleset that requires it. The matrix job names change with the
matrix, so a ruleset requires the aggregate `tests` check, never a single
combination. CodeQL reports its own checks outside these workflows; see
[CodeQL code scanning](governance.md#codeql-code-scanning).

The `main` ruleset requires `quality`, `tests`, and `workflow-analyzers`
from the GitHub Actions app, a branch that is up to date with `main`, and
CodeQL code scanning results. `smoke` runs only after a merge and is not
required, and `full-integration` runs only on demand and is never
required. See [required checks](governance.md#required-checks). Before
renaming a required job, change the ruleset in the same pull request, or the
pull request cannot merge.

## Failure propagation

A failing check fails its job, and a failing job fails the workflow run:

- Every `run` step uses `bash` with `-e` and `-o pipefail`, set through
  `defaults.run.shell`, so the first failing command ends the step with
  its exit status.
- No step uses `continue-on-error`, and no command masks an exit status.
- pre-commit exits with a non-zero status when any hook fails or modifies a
  file. `unittest` exits with a non-zero status when a test fails or errors,
  and `scripts/check_inventory.py` when it reports a violation.
  `scripts/run_tests.py` exits with a non-zero status when a test fails or
  errors, a module cannot be imported, no test runs, a skip is unexpected,
  Git is missing, or the interpreter is not the requested release.
- `sha256sum --check --strict` exits with a non-zero status when the
  actionlint archive does not match the pinned hash. actionlint exits with a
  non-zero status when it reports an error or cannot parse a workflow, and
  zizmor when it reports a finding or, with `--strict-collection`, cannot
  collect a workflow.
- The aggregate `tests` job depends on every matrix job and runs with
  `if: always()`. It succeeds only if the matrix result is `success`, so a
  failed, cancelled, timed-out, or skipped combination fails the `tests`
  check instead of leaving it missing or passing.
- `scripts/checkout_pinned_siblings.py` exits with a non-zero status when a
  pinned commit cannot be checked out and verified, and
  `scripts/run_full_integration.py` when a scenario or a requested smoke
  does not pass or its evidence is missing or rejected, as
  [full integration result](integration.md#full-integration-result)
  describes. The Full integration step and the report upload run after a
  failed sibling checkout only to keep the evidence; the failed step still
  fails the job. The aggregate `full-integration` job fails like `tests`.

## Security controls

| Control | Setting |
| --- | --- |
| Token permissions | `contents: read` at the workflow level; no job requests more, and no job uses OIDC or secrets. Only the online zizmor step receives the read-only `GITHUB_TOKEN`, as `GH_TOKEN`, and it runs only for pushes to `main`. A workflow that calls Full integration cannot give it more |
| Checkout credentials | `persist-credentials: false`, so later steps cannot use the token |
| Checked-out commit | `ref: ${{ github.sha }}`, the exact commit that triggered the run |
| Action pins | `actions/checkout` and `actions/setup-python` pinned to full commit SHAs, with the release tag in a comment |
| Untrusted input | No pull request title, body, branch name, or other event value is expanded into a shell command. Matrix values and the `core-smoke` input reach `run` scripts through environment variables, and an unknown `core-smoke` value fails the job |
| Triggers | `pull_request` runs contributor code without secrets or write access; `pull_request_target` and `workflow_run` are not used. Full integration runs only on `workflow_dispatch` and `workflow_call` |
| Timeouts | Ten minutes per `quality`, `smoke`, and `workflow-analyzers` job, 15 minutes per matrix combination, five minutes for the aggregate `tests` and `full-integration` jobs, and 60 minutes per Full integration platform |
| Concurrency | A new push to a pull request cancels the older PR, Tests, and Workflow analyzers runs. Runs for pushes to `main` are never cancelled, so every commit merged to `main` is checked |
| Runners and caches | GitHub-hosted ephemeral runners, no dependency cache, and no artifacts shared between jobs. Full integration uploads its reports as artifacts for people to download; no job downloads them |
| Managed repositories | Only Full integration fetches them, over HTTPS without credentials, at the pinned commits. Nothing from the community repository runs, and only the Core smoke builds and runs Core, as [coverage](integration.md#coverage) describes |
| Analysis | Every workflow passes actionlint and zizmor; see [workflow analyzers](#workflow-analyzers) |

Keep these controls when changing a workflow. Never expose secrets or a
token with write access to a job that runs pull request code.

### Action pins

| Action | Version | Commit |
| --- | --- | --- |
| `actions/checkout` | v7.0.1 | `3d3c42e5aac5ba805825da76410c181273ba90b1` |
| `actions/setup-python` | v7.1.0 | `6d4fd22b20465ccc0f7354476588e8df7c9ca0e0` |
| `actions/upload-artifact` | v7.0.2 | `cf430e030ddbb5b0abf93d22962f4752f3646cd9` |

On 2026-12-03, `git ls-remote` showed that each release tag of
`actions/checkout` and `actions/setup-python` points to the listed commit,
and on 2026-12-08 that the tag of `actions/upload-artifact` does. Dependabot proposes action updates as described in
[Dependabot updates](tooling.md#dependabot-updates). To update an action, by
hand or in a Dependabot pull request, review its release notes, verify that
the new tag resolves to the commit you pin, then update the SHA and the
version comment in every workflow and this table together:

```sh
git ls-remote https://github.com/actions/checkout refs/tags/v7.0.1
```

## Running the checks locally

Run the same commands from a clean checkout with the minimum supported
Python, as described in the [development guide](development.md). A local
run is not a CI result. Report it as local validation in the pull request.

## Limits

- The matrix covers one runner image per operating system: Windows Server
  2025 and Ubuntu 24.04 on x86-64, and macOS 15 on arm64. Other
  architectures and operating system versions are not run in CI.
- A `macos-15` job can be cancelled before it starts when no hosted runner
  is available. See [runner capacity](#runner-capacity).
- actionlint runs without ShellCheck and Pyflakes, so `run` scripts are
  not checked for shell or Python errors.
- CodeQL runs through GitHub's default setup, not a workflow in this
  repository. See [CodeQL code scanning](governance.md#codeql-code-scanning).
- Dependabot keeps the action pins current, but not the actionlint release
  pinned in `.github/workflows/workflow-analyzers.yml`; update it as
  described in [updating the analyzers](#updating-the-analyzers).
- The `smoke` check runs after a merge, so it cannot prevent a merge. The
  required pull request checks cover the same commands.
- Full integration runs on one image per operating system, with the Core
  smoke only on Linux and Windows x86-64. Other Core configurations, such
  as Clang, x86, shared libraries, and macOS builds, are left to Core's own
  CI. Its runs are not recorded automatically; see
  [platforms and validation](integration.md#platforms-and-validation).
- Release workflows are outside the scope of these workflows.

[actionlint]: https://github.com/rhysd/actionlint
[actionlint release]: https://github.com/rhysd/actionlint/releases/tag/v1.7.12
[zizmor]: https://docs.zizmor.sh/
[PyPI JSON API]: https://pypi.org/pypi/zizmor/json
[run #3]: https://github.com/OpenTLV/opentlv-workspace/actions/runs/48046702742
[run #4]: https://github.com/OpenTLV/opentlv-workspace/actions/runs/48046725986
