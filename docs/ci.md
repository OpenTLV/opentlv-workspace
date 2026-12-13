<!--
SPDX-FileCopyrightText: 2026 Marek Cingel
SPDX-License-Identifier: MIT
-->

# Continuous integration

This document describes the GitHub Actions workflows of the workspace, what
each one checks, how their security is restricted, and how to reproduce
them locally. The workflows that run on pull requests and pushes run only
workspace-owned checks and never clone, build, or test a managed
repository. Only the Full integration workflow, which a maintainer starts
directly or through the Release workflow, checks out the pinned commits of
the managed repositories and builds Core.

## Workflows

| Workflow | File | Triggers | Job (check name) | Checks |
| --- | --- | --- | --- | --- |
| PR | `.github/workflows/pr.yml` | Pull requests targeting `main` or [`develop`](#temporary-develop-branch), manual dispatch | `quality` | Installs the hash-locked contributor tools, runs `pip check`, and runs every pre-commit hook on all files |
| Tests | `.github/workflows/tests.yml` | Pull requests targeting `main` or `develop`, pushes to `main` or `develop`, manual dispatch | `tests` | Runs the layout check and the offline workspace tests on Ubuntu 24.04 with CPython 3.11, and fails on an unexpected skip |
| Workflow analyzers | `.github/workflows/workflow-analyzers.yml` | Pull requests targeting `main` or `develop`, pushes to `main` or `develop`, manual dispatch | `workflow-analyzers` | Checks every workflow with actionlint, and every workflow and the Dependabot configuration with zizmor |
| Full integration | `.github/workflows/full-integration.yml` | Manual dispatch, calls from another workflow of this repository | `full-integration` | Checks out the pinned commits, runs full integration of both checkout scenarios on Linux, Windows, and macOS, with the Core smoke on Linux and Windows and checkout provenance only on macOS, and uploads the reports |
| Release | `.github/workflows/release.yml` | Manual dispatch on `main` | `candidate`, `release-gate`, `attest`, `publish` | Validates the version and [Full integration evidence](#release-gate) for the reviewed commit, attests both release snapshots and publishes its signed tag and GitHub Release |

The `quality`, `tests`, and `workflow-analyzers` jobs run on GitHub-hosted
Ubuntu 24.04 x86-64 runners with CPython 3.11, the [supported minimum](layout.md#python-support).
The `tests` job is described in [regression tests](#regression-tests), and
the platforms of full integration in [full integration](#full-integration).
Routine pull request and push checks therefore run on Linux only. Full
integration is the deliberate cross-platform check on Linux, Windows, and
macOS; it does not run the workspace tests on those platforms.

### Temporary develop branch

During the Git submodule migration (#111), migration pull requests target
the temporary `develop` branch instead of `main`. The PR, Tests, and
Workflow analyzers workflows therefore also run for pull requests targeting
`develop` and for pushes to it, with the same jobs, check names,
permissions, and concurrency rules as for `main`. Full integration and
Release are unchanged, and Release still publishes only from `main`.

The `develop` triggers are temporary. After the migration merges into
`main`, a cleanup pull request removes them before the 0.2.0 release. The
[governance record](governance.md#temporary-develop-branch) describes the
branch protection and the whole procedure.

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
would make. The hooks include the layout check. The
[`tests` job](#regression-tests) runs the workspace tests separately.

### Regression tests

The `Tests` workflow runs the workspace's own checks in a single job,
`tests`, on one platform and with one Python release. It checks the pull
request merge commit and runs again on each push to `main` or `develop` to
check the resulting commit.
To check a ref on demand, use **Run workflow** in **Actions → Tests**.

| Runner image | Architecture | CPython |
| --- | --- | --- |
| `ubuntu-24.04` | x86-64 | 3.11 |

CPython 3.11 is the [supported minimum](layout.md#python-support), so the
job also shows that the scripts use no language feature or standard library
module of a newer release. Newer CPython releases and the Windows and macOS
code paths are not tested in CI; see
[tested platforms and Python releases](testing.md#tested-platforms-and-python-releases)
for what this leaves to local runs.

The job installs no contributor tools and runs:

```sh
python scripts/check_layout.py --revision <commit>
python scripts/run_tests.py --python 3.11
```

The layout check reads `.gitmodules` and the Gitlinks of the checked
commit, `github.sha`, so it never depends on the index of the runner. The
job initializes no submodule; the tests create their own fixture
repositories.

- **Interpreter.** `actions/setup-python` installs CPython 3.11, and the
  job fails if the runner image has no such release. `--python 3.11` then
  fails unless the interpreter is a final CPython 3.11 release, so a
  fallback to another Python cannot pass.
- **Recorded versions.** `scripts/run_tests.py` prints the platform, the
  Python and Git versions, and whether symbolic links can be created
  before it runs the suite with `-v` detail.
- **Git.** The runner fails if Git is missing instead of skipping the tests
  that need it. Every hosted image includes Git.
- **Skips.** The runner fails if a test is skipped for a reason that
  [expected skips](testing.md#expected-skips) does not list for Linux, so
  only the two Windows-only tests may be skipped.
- **No redundant hooks.** The job does not run pre-commit. Linting,
  formatting, and licensing checks run in the `quality` job.
- **Fail closed.** The job is itself the required `tests` check and has no
  condition, so it is never skipped. A failed, cancelled, or timed-out run
  fails the check, and a run that never starts leaves it missing, which
  also blocks a merge.

Until 0.2.0, the workflow ran the same commands in 15 jobs, on
`windows-2025`, `ubuntu-24.04`, and `macos-15` with CPython 3.11 to 3.15,
behind an aggregate `tests` job. The workspace scripts only read Git
checkouts and write reports with the standard library, and native Git now
initializes and updates the submodules, so a regression matrix of that
size cost more hosted runner time than it protected; see
[#124](https://github.com/OpenTLV/opentlv-workspace/issues/124).

#### Runner capacity

GitHub has limited capacity for hosted macOS arm64 runners, which only the
[Full integration](#full-integration) workflow uses. A job that no runner
acquires is cancelled when its time limit ends, with the annotation *The
job was not acquired by Runner of type hosted even after multiple
attempts*. The cancelled job has no steps and no log, and the aggregate
check of the workflow fails, because it requires every platform to
succeed. This happened to several `macos-15` jobs of the former test matrix
on 2026-12-03, while the same jobs passed in about one minute when a runner
acquired them.

A cancelled job without steps is not a test result. Re-run the failed jobs
of the run. Never make an aggregate check ignore a cancelled job, because a
cancellation can also hide a hanging step. A job that has steps and was
cancelled by its time limit is a failure and must be investigated.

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
- **zizmor online.** Pushes to `main` or `develop` run zizmor without
  `--offline`. The online step receives the job's read-only `GITHUB_TOKEN`
  as `GH_TOKEN` and also runs the audits that query GitHub, such as
  `impostor-commit`, which rejects a pinned commit that is not part of the
  action's repository, and `ref-version-mismatch`, which rejects a version
  comment that does not match the pinned commit.
- **Thresholds.** zizmor fails on any finding at its default persona and
  severity. No `--exit-codes`, `--min-severity`, or `--min-confidence`
  option, configuration file, or `continue-on-error` weakens either tool.
- **Separate tools.** `requirements-actions.txt` is separate from the
  contributor lock and is not installed by the `quality` job. zizmor has no
  Python dependencies, and the file lists the hashes of every published
  wheel of the pinned release, so it installs on Linux, Windows, and macOS.

#### Suppressions

Fix a finding instead of suppressing it. If an exception is unavoidable,
use an inline `# zizmor: ignore[<rule>]` comment on the affected line, never
a configuration file or a whole-rule ignore. Record the security rationale
next to the comment and in this section, and describe the remaining risk in
the pull request.

| Location | Rule | Rationale |
| --- | --- | --- |
| The `full-remote` and `full-existing` jobs of `.github/workflows/release.yml` | `self-repository` | zizmor asks for GitHub's `$/` self-repository syntax instead of `./.github/workflows/full-integration.yml`, but actionlint 1.7.12, the latest release, rejects `$/` in a reusable workflow call. GitHub reads a local reusable workflow from the commit of the calling run, and a job that calls one has no earlier step that could change the file, so the runtime file system risk that the rule addresses does not apply. The remaining difference is that a policy that requires pinned references does not count `./` as pinned. Switch to `$/` once actionlint accepts it. |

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
workflow of this repository calls it with `workflow_call`, as the
[release gate](#release-gate) does. [Reproducing full integration](integration.md#reproducing-full-integration)
gives the local commands.

| Input | Values | Default | Meaning |
| --- | --- | --- | --- |
| `core-smoke` | `remote`, `existing`, or `none` | `remote` | The [checkout scenario](integration.md#checkout-scenarios) of the [Core smoke](integration.md#core-smoke) on the platforms that run it, or `none` for checkout provenance only. Any other value fails every platform. |

The workspace revision is the commit of the chosen ref, and the pins are
the Gitlinks of that commit. No input overrides a pin, so the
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
  of Core's MSVC jobs. The smoke report records the CMake and compilers
  that actually ran.
- **Scope.** Full integration is the only CI run on Windows and macOS. It
  checks that the workspace scripts verify and report the real pins on
  each platform, and on Linux and Windows that Core builds. It does not run
  the workspace tests there, so it is no substitute for the platform-specific
  tests that [regression tests](#regression-tests) leave to local runs.
- **Steps.** Each job checks out the workspace revision into
  `opentlv-workspace/` in the runner's work directory and runs, with the
  minimum supported CPython:

  ```sh
  python scripts/check_layout.py --revision <workspace revision>
  git -c protocol.file.allow=never submodule update --init --checkout
  python scripts/run_full_integration.py --core-smoke <scenario>
  ```

- **Submodules.** `actions/checkout` initializes no submodule. The job
  [initializes them](integration.md#initializing-the-submodules) at their
  Gitlinks, without `--recursive` and without local file transport, so in
  CI the existing scenario verifies fresh checkouts of the pins, not a
  contributor's checkouts. The remote scenario and a remote smoke fetch the
  pins again into their own temporary directory.
- **Evidence after a failure.** Full integration also runs when the
  submodules failed to initialize, so that its reports record why the
  existing scenario fails. It does not run when the layout check fails,
  because no pin can then be resolved.
- **Artifacts.** The job uploads `build/integration/full/` of the workspace
  checkout as the artifact `full-integration-<core-smoke>-<runner image>`,
  such as `full-integration-remote-ubuntu-24.04`, whenever full
  integration ran, also after a failure: `existing.json`, `remote.json`, the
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
- **Concurrency.** Runs are never cancelled by another run. The group
  includes the `core-smoke` input, so the two calls of one release run
  run side by side.

A `macos-15` job can wait for a runner, as described in
[runner capacity](#runner-capacity); re-run it instead of ignoring it.

### Release gate

The `Release` workflow is the release workflow of the workspace. Its
release gate accepts a candidate commit only with complete, passed Full
integration evidence of exactly that commit, produced in the same run.
Once the gate and snapshot attestation pass, the [publish job](#release-publication)
can publish the signed tag and GitHub Release. A maintainer dispatches the workflow on
`main` with the reviewed candidate SHA and changelog version, for example
`0.1.0-rc.1`.

```sh
gh workflow run release.yml --ref main -f candidate-sha="$CANDIDATE_SHA" -f version=0.1.0-rc.1
```

| Input | Meaning |
| --- | --- |
| `candidate-sha` | Required. The full 40-digit lowercase commit SHA of the reviewed candidate. It must be the commit at the tip of `main` when the workflow is dispatched. |
| `version` | Required. A full SemVer such as `0.1.0-rc.1` or `0.1.0`, without a leading `v`. It must match the first dated section of the candidate's `CHANGELOG.md` exactly. |

| Job (check name) | What it does |
| --- | --- |
| `candidate` | Fails unless the run is a `workflow_dispatch` on protected `main`, `candidate-sha` is the dispatch commit, and the shared notes CLI accepts the version and changelog from that commit. It outputs the captured commit for later jobs. |
| `full-remote`, `full-existing` | Call [Full integration](#full-integration) at the dispatch commit with `core-smoke` set to `remote` and to `existing`. Each run checks both checkout scenarios on all three platforms, so the six platform jobs and both aggregate jobs, such as `full-remote / full integration (ubuntu-24.04)` and `full-existing / full-integration`, are reported as checks of the release run. |
| `release-gate` | Runs with `if: always()`, so it fails instead of going missing when a job that it needs failed, was cancelled, or was skipped. It checks the evidence with `scripts/release_gate.py` and uploads the two release snapshots as the artifact `release-snapshots`. |
| `attest` | Downloads the snapshot artifact by the ID returned by `release-gate`, verifies its ZIP digest, and records GitHub build provenance for both snapshot JSON files. |
| `publish` | Requires successful `candidate`, `release-gate`, and `attest` jobs on protected `main`. Re-extracts the release notes from the tested commit and invokes the shared publisher in the protected `release` environment. |

GitHub fixes the commit of a run when it is dispatched, also for its
re-runs, so the called workflows check out the captured commit even when
`main` advances during the run. The gate does not rely on that alone. It
requires `candidate`, `full-remote`, and `full-existing` to have succeeded
and the captured commit to be the commit of the run. It then saves the
GitHub API records of the run, of the latest attempt of each of its jobs,
and of its artifacts, downloads the `full-integration-*` artifacts of the
run, and runs:

```sh
python scripts/release_gate.py --revision <candidate SHA> --run-id <run ID> --run run.json --jobs jobs.json --artifacts artifacts.json --evidence <artifacts directory>
```

The script collects every problem, prints one `error:` line on standard
error for each, and writes the snapshots only if it finds none:

1. **Run.** The run is of the repository `OpenTLV/opentlv-workspace`, also
   as its head repository, with the workflow file
   `.github/workflows/release.yml`, the event `workflow_dispatch`, the
   branch `main`, and the candidate as its commit.
2. **Jobs.** The list of jobs is complete. `candidate` and the three
   platform jobs and the aggregate `full-integration` job of each Full
   integration run each appear exactly once, completed with the conclusion
   `success`, in this run, at the candidate commit. A failed, cancelled,
   skipped, unfinished, missing, or repeated job fails the gate.
3. **Artifacts.** The list of artifacts is complete. Each of the six
   artifacts `full-integration-<core-smoke>-<runner image>` appears exactly
   once, unexpired, from this run at the candidate commit. Any other
   artifact whose name starts with `full-integration-` fails the gate.
4. **Reports.** The download holds exactly those six directories. Each has
   `full-integration.json`, `existing.json`, and `remote.json`; the Linux and
   Windows directories also have `core-smoke/report.json`, and the macOS
   directories must have no Core smoke evidence. Every report must follow
   its documented format according to the independent oracles
   `report_violations()`, `smoke_report_violations()`, and
   `full_report_violations()` of `tests/support.py`, which share no code
   with the scripts that write the reports, as
   [Workspace testing](testing.md#integration-test-ownership) explains.
   Each provenance and Core smoke report must also pass the checks that
   [full integration](integration.md#scenario-outcomes) applies to a passed
   run with the pins of the candidate, and record the candidate as its
   workspace revision. The aggregated report and the smoke toolchain must
   record the platform of their runner image (`Linux` `x86_64`, `Windows`
   `AMD64`, or `Darwin` `arm64`), and the aggregated report the smoke
   scenario of its run, or `null` on macOS.
5. **Snapshots.** For each run, the three aggregated reports must give the
   [release snapshot](integration.md#release-snapshot) of the candidate
   checkout, with every rule of that section: the checkout is clean and at
   the candidate, the pins are valid, and every report says passed for
   exactly that commit and those pins. The snapshots are written to
   `build/release/snapshot-remote.json` and
   `build/release/snapshot-existing.json` in the candidate checkout. One
   snapshot per run keeps one report per platform in each, as the snapshot
   requires.

| Exit status | Meaning |
| --- | --- |
| `0` | The candidate passed and both snapshots were written. |
| `1` | A check failed, or a snapshot cannot be written. No snapshot is written when a check fails. |
| `2` | Usage error, such as a `--revision` that is not a full commit SHA. |

To reproduce the gate for a finished run, save the same three API records
with `gh api`, as the `Save the run, its jobs, and its artifacts from the
GitHub API` step does, download the artifacts with
`gh run download <run ID> --pattern 'full-integration-*' --dir <artifacts directory>`,
and run the script from a clean checkout of the candidate. Check a
downloaded snapshot with `python scripts/release_snapshot.py verify`, giving
the three `full-integration.json` reports of its run as `--evidence`.

- **Credentials.** Candidate and Full integration jobs have `contents: read`.
  The gate also has `actions: read` and passes its read-only `GITHUB_TOKEN` to
  the step that saves the API records. Only `attest` can request an OIDC
  identity and write attestations. Only `publish` uses the `release`
  environment and its credentials.
- **Fresh evidence.** Each release run produces its own Full integration
  evidence. Reports of another run, of a manual Full integration run, or of
  another commit are never accepted. A change merged to `main` makes its
  new tip a new candidate that needs its own release run.
- **Re-runs.** **Re-run failed jobs** keeps the dispatch commit. The jobs
  are read with `filter=latest`, so a job that passed in an earlier
  attempt and was carried over still counts, while the re-run job counts
  with its new result. If a re-run leaves two artifacts of the same name,
  or `release-snapshots` already exists, the gate fails; dispatch a new
  run instead.
- **Coverage.** The gate keeps the limits of full integration. macOS gets
  checkout provenance only. On Linux and Windows the Core smoke adds
  runtime coverage for Core. All other repositories receive checkout
  provenance on every platform.

### Release publication

The candidate and publish jobs check out the [same reviewed release tools]
from OpenTLV/.github at a full commit SHA. Both run `scripts/release_notes.py`
against the candidate's root `CHANGELOG.md`. A missing, empty, or mismatched
dated section fails validation. The publisher names the tag `v<version>`
and the Release `OpenTLV Workspace <version>`. SemVer prereleases are
published with GitHub's prerelease flag.

GitHub supports artifact attestations for public repositories on current
plans. Workspace stores provenance for both snapshots with GitHub and
retains the snapshot files and Full integration reports as Actions
artifacts of the publishing run. See [independent verification](release-verification.md)
for download, checksum, public source archive, and attestation checks.
[GitHub artifact attestation support]

The shared publisher checks the signed annotated tag's embedded name,
direct commit target, and OpenPGP signing fingerprint before it creates
the Release. The `release-publication` concurrency group serializes this
job across versions and lets in-progress publication finish. Use
**Re-run failed jobs** on the original release run after an interruption
to retain the candidate SHA and version. The publisher reuses a tag
only after verifying it and accepts an existing Release only when its
metadata matches the candidate. A conflict stops publication and leaves
the remote tag unchanged. See the [organization release policy] for retry
behavior and key rotation.

Before the first dispatch, a maintainer verifies the following settings
for `OpenTLV/opentlv-workspace` in GitHub, following the [organization release policy].

- The organization release App is installed on this repository and is
  absent from branch bypass lists. Generate a dedicated App PEM for this
  repository. The workflow token is scoped to this repository with
  Contents and Workflows write access. GitHub can require the latter if
  workflow files on `main` change after dispatch.
- The protected `release` environment allows only the literal branch
  `main` and has no tag deployment rules. Store `RELEASE_APP_CLIENT_ID`
  and `RELEASE_SIGNING_FINGERPRINT` as environment variables and
  `RELEASE_APP_PRIVATE_KEY` and `RELEASE_SIGNING_KEY` as environment secrets.
  Keep the approved public key, its full signing fingerprint, the owner,
  and the approval record independently of the workflow.
- Two separate active tag rulesets cover the repository. The immutable
  ruleset prevents updates and deletions of all tags with an empty bypass
  list. The creation ruleset restricts `v*` creation to the release App,
  with that App as its sole bypass. Verify the effective rules and bypass
  actors, including any inherited rules.
- If the organization restricts allowed actions, the allowlist permits the
  pinned `actions/attest` and `actions/create-github-app-token` versions.

## Check names

The job names `quality`, `tests`, `workflow-analyzers`,
`full-integration`, `candidate`, and `release-gate` are the check names that
GitHub reports. Keep them stable: renaming a job changes the check name and
breaks any ruleset that requires it. `scripts/release_gate.py` also expects
the names of the Release and Full integration jobs, and a test checks them
against both workflow files. The regression tests run in the single
`tests` job, so the required check is the job itself and no job name
depends on a matrix. CodeQL reports its own checks outside these
workflows; see [CodeQL code scanning](governance.md#codeql-code-scanning).

The `main` ruleset requires `quality`, `tests`, and `workflow-analyzers`
from the GitHub Actions app, a branch that is up to date with `main`, and
CodeQL code scanning results. The push run of `tests` records the result for
the merged commit. The on-demand `full-integration`, `candidate`, and `release-gate` checks
are optional.
See [required checks](governance.md#required-checks). Before
renaming a required job, change the ruleset in the same pull request, or the
pull request cannot merge.

## Failure propagation

A failing check fails its job, and a failing job fails the workflow run:

- Every `run` step uses `bash` with `-e` and `-o pipefail`, set through
  `defaults.run.shell`, so the first failing command ends the step with
  its exit status.
- No step uses `continue-on-error`, and no command masks an exit status.
- pre-commit exits with a non-zero status when any hook fails or modifies a
  file. `scripts/check_layout.py` exits with a non-zero status when it
  reports a violation.
  `scripts/run_tests.py` exits with a non-zero status when a test fails or
  errors, a module cannot be imported, no test runs, a skip is unexpected,
  Git is missing, or the interpreter is not the requested release.
- `sha256sum --check --strict` exits with a non-zero status when the
  actionlint archive does not match the pinned hash. actionlint exits with a
  non-zero status when it reports an error or cannot parse a workflow, and
  zizmor when it reports a finding or, with `--strict-collection`, cannot
  collect a workflow.
- The `tests` job runs the regression tests itself and has no condition,
  so it is never skipped. A failed, cancelled, or timed-out run fails the
  `tests` check, and a run that never starts leaves the required check
  missing, which blocks a merge.
- `git submodule update` exits with a non-zero status when a pinned commit
  cannot be fetched or checked out, and
  `scripts/run_full_integration.py` when a scenario or a requested smoke
  does not pass or its evidence is missing or rejected, as
  [full integration result](integration.md#full-integration-result)
  describes. The Full integration step and the report upload run after a
  failed submodule initialization only to keep the evidence; the failed step still
  fails the job. The aggregate `full-integration` job depends on every
  platform and runs with `if: always()`, so a failed, cancelled, or skipped
  platform fails it instead of leaving it missing or passing.
- The `release-gate` job also runs with `if: always()` and fails unless
  `candidate` and both Full integration runs succeeded.
  `scripts/release_gate.py` exits with a non-zero status when any check of
  the [release gate](#release-gate) fails, and the snapshot upload fails
  the job if there is no snapshot.

## Security controls

| Control | Setting |
| --- | --- |
| Token permissions | `contents: read` at the workflow level. The gate adds `actions: read` to read its run evidence. Only `attest` grants `id-token: write` and `attestations: write`. The `GITHUB_TOKEN` stays read-only in `publish`, which uses a separate, repository-scoped App token and signing key from the `release` environment |
| Checkout credentials | `persist-credentials: false`, so later steps cannot use the token |
| Checked-out commit | Workspace checkouts use `ref: ${{ github.sha }}`, the exact commit of the run. The gate and publisher require the captured candidate to match that commit. The release tools use a separate full-SHA checkout |
| Action pins | Every action pinned to a full commit SHA, with the release tag in a comment; see [action pins](#action-pins) |
| Untrusted input | Matrix values and the `core-smoke`, `candidate-sha`, and `version` inputs reach `run` scripts through environment variables and are validated before use |
| Triggers | `pull_request` runs contributor code without secrets or write access; `pull_request_target` and `workflow_run` are not used. Full integration runs only on `workflow_dispatch` and `workflow_call`, and Release only on `workflow_dispatch` on `main` |
| Timeouts | Ten minutes per `quality` and `workflow-analyzers` job, 15 minutes for `tests`, five minutes for the aggregate `full-integration` job and for `candidate` and `attest`, 60 minutes per Full integration platform, and ten minutes each for `release-gate` and `publish` |
| Concurrency | A new push to a pull request cancels the older PR, Tests, and Workflow analyzers runs. Pushes to `main` or `develop`, Full integration, and release validation each keep their own runs. Release publication shares a single group across versions |
| Runners and caches | GitHub-hosted ephemeral runners with no dependency cache. The gate downloads the Full integration report artifacts of its own run and `attest` downloads the snapshots uploaded by that gate |
| Managed repositories | Full integration verifies [checkout provenance](integration.md#coverage) for every pinned revision over HTTPS without credentials. Only the Core smoke builds and runs code. The Release workflow separately pins the shared tools it runs |
| Analysis | Every workflow passes actionlint and zizmor; see [workflow analyzers](#workflow-analyzers) |

Keep these controls when changing a workflow. Never expose secrets or a
token with write access to a job that runs pull request code.

### Action pins

| Action | Version | Commit |
| --- | --- | --- |
| `actions/checkout` | v7.0.1 | `3d3c42e5aac5ba805825da76410c181273ba90b1` |
| `actions/setup-python` | v7.1.0 | `6d4fd22b20465ccc0f7354476588e8df7c9ca0e0` |
| `actions/upload-artifact` | v7.0.2 | `cf430e030ddbb5b0abf93d22962f4752f3646cd9` |
| `actions/download-artifact` | v8.0.2 | `9000827ccba6bdab643e8b6fd33ac0654aef8333` |
| `actions/attest` | v4.2.2 | `1e69f48acb82d1966a394da916b4c1698aa569d6` |
| `actions/create-github-app-token` | v3.4.0 | `f418cff399f7aef4c2f0ad47e25ca7a6abbdd6fc` |

On 2026-12-03, `git ls-remote` showed that each release tag of
`actions/checkout` and `actions/setup-python` points to the listed commit,
on 2026-12-08 that the tag of `actions/upload-artifact` does, and on
2026-12-09 that the tag of `actions/download-artifact` does. The GitHub
API confirmed the `actions/attest` and `actions/create-github-app-token` tags
on 2026-12-11.
Dependabot proposes action updates as described in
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

- The regression tests run only on Ubuntu 24.04 x86-64 with CPython 3.11.
  Windows and macOS behavior, such as `PATH` quoting, execute permissions,
  junctions, symbolic link privileges, and case-insensitive file systems,
  and CPython 3.12 and newer are tested only in local runs; see
  [tested platforms and Python releases](testing.md#tested-platforms-and-python-releases).
  A regression on those platforms or releases can merge unnoticed until a
  local run or Full integration finds it.
- A `macos-15` Full integration job can be cancelled before it starts when
  no hosted runner is available. See [runner capacity](#runner-capacity).
- actionlint runs without ShellCheck and Pyflakes, so `run` scripts are
  not checked for shell or Python errors.
- CodeQL runs through GitHub's default setup, not a workflow in this
  repository. See [CodeQL code scanning](governance.md#codeql-code-scanning).
- Dependabot keeps the action pins current, but not the actionlint release
  pinned in `.github/workflows/workflow-analyzers.yml`; update it as
  described in [updating the analyzers](#updating-the-analyzers).
- Full integration runs on one image per operating system, with the Core
  smoke only on Linux and Windows x86-64. Other Core configurations, such
  as Clang, x86, shared libraries, and macOS builds, are left to Core's own
  CI. Its runs are not recorded automatically; see
  [platforms and validation](integration.md#platforms-and-validation).
- actionlint does not accept the `$/` self-repository syntax yet, so the
  Release workflow keeps one [suppression](#suppressions).

[actionlint]: https://github.com/rhysd/actionlint
[actionlint release]: https://github.com/rhysd/actionlint/releases/tag/v1.7.12
[zizmor]: https://docs.zizmor.sh/
[PyPI JSON API]: https://pypi.org/pypi/zizmor/json
[GitHub artifact attestation support]: https://docs.github.com/en/actions/how-tos/secure-your-work/use-artifact-attestations/use-artifact-attestations
[same reviewed release tools]: https://github.com/OpenTLV/.github/tree/c46a3e394f1537e3b0ce28b75b1a599c8e0a8ff6/scripts
[organization release policy]: https://github.com/OpenTLV/.github/blob/c46a3e394f1537e3b0ce28b75b1a599c8e0a8ff6/docs/releases.md
[run #3]: https://github.com/OpenTLV/opentlv-workspace/actions/runs/48046702742
[run #4]: https://github.com/OpenTLV/opentlv-workspace/actions/runs/48046725986
