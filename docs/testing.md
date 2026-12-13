<!--
SPDX-FileCopyrightText: 2026 Marek Cingel
SPDX-License-Identifier: MIT
-->

# Workspace testing

This document is the testing contract of the workspace. It describes how to
run the tests, how tests and fixtures are written, what a change must cover,
which work owns the integration tests, which platform assumptions the tests
make, and on which platforms and Python versions the suite has been run.
It covers only the tests under `tests/`. Managed repositories have their own
test suites, which the workspace never runs. CI workflows are outside this
document; see [hosted CI](#hosted-ci).

The [development guide](development.md#run-the-local-checks) describes the
everyday local checks. The supported Python versions are defined in
[Python support](layout.md#python-support).

## Running the suite

The tests use only the standard library `unittest` module and need no
virtual environment. From the repository root, run:

```sh
python -m unittest discover --start-directory tests --top-level-directory .
```

Add `-v` to list every test with its result and skip reason. To run the
suite with a specific interpreter, call it directly:

| Platform | Example |
| --- | --- |
| Windows | `py -3.11 -m unittest discover --start-directory tests --top-level-directory . -v` |
| Linux and macOS | `python3.11 -m unittest discover --start-directory tests --top-level-directory . -v` |

A successful run ends with `OK`, followed by the number of skipped tests,
for example `OK (skipped=5)`. Compare the skipped tests with the
[expected skips](#expected-skips). Investigate any skip outside that list.

To run part of the suite while working on a change, name a module or class,
or select tests by a substring of their names with `-k`:

```sh
python -m unittest tests.opentlv_workspace.test_submodules -v
python -m unittest tests.opentlv_workspace.test_submodules.ReadSubmodulesTest -v
python -m unittest discover --start-directory tests --top-level-directory . -k redact
```

To run the suite and also check the skips, as the hosted
[`tests` job](ci.md#regression-tests) does, run:

```sh
python scripts/run_tests.py
```

It prints the platform, the Python and Git versions, and whether symbolic
links can be created, runs the full suite with `-v` detail, and fails if
Git is missing or a test is skipped for a reason that
[expected skips](#expected-skips) does not list for the platform. Add
`--python 3.X` to also fail unless the interpreter is a final CPython 3.X
release.

A partial run does not replace the full run. Before opening a pull request,
run the full suite with `python scripts/run_tests.py`. The pre-commit hooks
do not run the tests, so a successful commit does not mean that they pass.

## Test layout

| Path | Contents |
| --- | --- |
| `tests/opentlv_workspace/test_<module>.py` | Tests of the module `scripts/opentlv_workspace/<module>.py`. They call its functions directly. |
| `tests/test_<script>.py` | Tests of the script `scripts/<script>.py`. They run it in a subprocess with `sys.executable`, as a contributor would, and check its output, exit status, and effect on the file system. |
| `tests/support.py` | Shared fixture helpers, described in [fixture conventions](#fixture-conventions). |
| `tests/test_support.py` | Tests of the fixture helpers themselves, including Git isolation. |
| `tests/fixtures/` | Static test data, if a test ever needs a file that it cannot generate. The suite currently generates all of its data. |

`tests/__init__.py` adds `scripts/` to the import path, so tests import
`opentlv_workspace` exactly as the scripts do. Tests never import code from
a managed repository.

Test modules follow these rules:

- Use only the standard library: `unittest`, `unittest.mock`, `tempfile`,
  and `subprocess`. Adding a test framework or plugin changes the
  [contributor tooling](tooling.md) and needs its own issue.
- Name test classes after the behavior or function they cover, such as
  `ReadSubmodulesTest` or `RedactRemoteTest`, and give each test method a name that
  states the expected outcome.
- A test that depends on a platform or on Git skips itself with
  `unittest.skipIf`, `unittest.skipUnless`, or `self.skipTest` and a reason
  that names the missing condition. Add every new skip to
  [expected skips](#expected-skips) in the same pull request.

## Fixture conventions

Tests build every input they need in a temporary directory and never read
or change files outside it, including the host checkout, its
submodules, and the contributor's home directory.

- **Temporary directories.** Create one with `tempfile.TemporaryDirectory()`
  in `setUp`, register its cleanup with `self.addCleanup`, and call
  `.resolve()` on the path before use, so that the macOS `/var` link is
  not mistaken for an alias.
- **Text files.** Write them with `write_text()`, which uses UTF-8 and LF
  line endings on every platform.
- **Submodule declarations and editor workspaces.** Render them with
  `gitmodules_text()` and `workspace_text()`, starting from
  `VALID_ENTRIES` and `VALID_REVISIONS`, or from `entry(**overrides)` for a
  single changed field, so that the test does not depend on the current
  list of managed repositories or their pinned revisions. The revisions in
  `VALID_REVISIONS` are synthetic. The only exception is a test whose
  purpose is to validate the real `.gitmodules`, Gitlinks, and
  `opentlv.code-workspace`, such as the checks that the real layout is
  valid, that every managed repository has a runtime contract, and that
  full integration passes for exactly the managed repositories. Such a test
  reads the real files and Git objects without changing them, and never
  inspects the contributor's submodule checkouts.
- **Host checkouts.** `make_host()` creates a host repository whose index
  holds `.gitmodules`, an editor workspace, and one Gitlink per entry,
  without a commit, and `set_gitlinks()` stages other Gitlinks.
  `break_submodules()` commits a `.gitmodules` that the layout check
  rejects. `copy_scripts()` copies the current `scripts/` into a host for
  tests that run a script.
- **Git isolation.** A test that runs Git, directly or through the code
  under test, calls `isolate_git(self, directory)` in `setUp` before any
  Git command. It removes the contributor's `GIT_*` variables, ignores the
  global and system configuration, and allows only local paths as remotes.
  It also disables automatic maintenance and garbage collection, so no
  background Git process changes a checkout after a fixture command
  returns.
  `run_git()` refuses to run outside it. Skip such a test class with
  `@unittest.skipIf(SYSTEM_GIT is None, "Git is not installed")`.
- **Repositories and remotes.** `make_checkout()` creates a checkout with
  one commit on `main`, made by a fixed fixture identity with commit
  signing disabled. `make_remote()` creates a bare repository to clone
  from. Pass `remotes=` to `isolate_git()` to serve SSH remotes of the form
  `git@<host>:<owner>/<name>.git` from those bare repositories. HTTPS and
  Git protocol remotes are always refused, so no test contacts a server.
- **Pinned workspaces.** `make_pinned_workspace()` creates a remote for
  each of `VALID_ENTRIES` and a committed host whose Gitlinks pin their
  commits. Its `init_submodules()` initializes the submodules as a
  contributor does, with a URL rewrite from HTTPS to the fixture SSH
  remotes that applies to that command only, and `pin()` commits other
  Gitlinks, such as an unknown commit.
- **Checking for changes.** Take a `snapshot()` or `tree()` of a directory
  before and after the code under test, and compare them to prove that
  nothing was created, removed, or changed. Run a script with `python -B`
  in such a test, so that bytecode caches do not appear as changes.
- **Time limits.** Fixture Git commands stop after
  `FIXTURE_TIMEOUT_SECONDS`, so a command that waits for input or the
  network fails the test instead of hanging the suite.
- **Provenance reports.** Check every report that a test produces with
  `report_violations()`, and expect an empty list, before checking what
  the report says. See [integration test ownership](#integration-test-ownership).

Add a helper to `tests/support.py` when two test modules need the same
fixture, and test the helper in `tests/test_support.py` if it isolates or
guards anything.

## Coverage expectations

The suite has no line coverage threshold. Instead, every change to
`scripts/` keeps these expectations in the same pull request:

- Each public function and each script has tests for its successful paths
  and for every documented failure, such as an invalid `.gitmodules`, a
  missing Git, an uninitialized submodule, or a failed fetch.
- Each diagnostic that a script can print is triggered by at least one test
  that checks the message and the exit status.
- Code that must not change files, such as inspection, dry runs, and
  failure handling, is checked with a snapshot before and after.
- Remote URLs are checked in every form that the code accepts, and no test
  output or diagnostic contains credentials.
- Platform-specific behavior has a test on each platform it applies to, and
  the [platform assumptions](#platform-assumptions) table lists it.
- A fixed bug gets a test that fails without the fix.

Reviewers check these expectations instead of a coverage report. A change
that leaves a gap records it, and the follow-up issue, in the pull request.

### What the suite does not test

The workspace relies on native Git for its submodules: Git clones,
initializes, updates, and stages them, and the workspace only reads them.
The suite therefore tests what the workspace adds, not Git itself:

- Test a Git behavior only where the workspace depends on it and could get
  it wrong, such as reading the pins from the index or from a commit,
  Gitlink-only changes that `git status` hides under `ignore = all`,
  changes hidden by `assume-unchanged`, `skip-worktree`, configuration, or
  replace objects, `origin` rewritten by `insteadOf`, and checkouts that
  must not be changed. Use a small number of representative fixtures.
- Do not add tests that only show what a Git command does, such as how
  `git submodule update` or `git status` behave in general.
- Test a failure once at the lowest level that decides it, usually a
  module test, and once at each boundary that adds its own behavior, such
  as an exit status, a printed diagnostic, or a report. Do not repeat the
  same failure through every script that passes it on. For example,
  `test_verification.py` covers each way a checkout can fail
  verification, and the script tests run one or two of them to check how
  they are reported.
- Keep every test of evidence and release integrity: the report formats,
  rejected, stale, or contradictory evidence, exact-candidate checks, and
  the release gate.

## Integration test ownership

Pinned integration was implemented in [#9], *Implement pinned repository
integration*. Its tests were added in the same pull requests as the code,
and the suite contains no placeholders for them. Full integration, the
Core smoke, and the aggregated report belong to [#10], and the submodule
layout to [#112], and they are tested as described below.

Every area below has positive and negative tests. The module tests call
the code directly, and `tests/test_check_integration.py` runs
`scripts/check_integration.py` end to end, as a contributor or CI job
would:

| Area | Required coverage | Tests |
| --- | --- | --- |
| Submodule layout and pins | A valid `.gitmodules` with its Gitlinks is accepted from the index and from a commit. An unknown section or key, a missing, repeated, or wrong `ignore`, a path outside `repos/` or not equal to the name, a non-canonical URL, the host repository, a duplicate, an unsorted entry, a missing or extra Gitlink, a merge conflict, and an invalid revision are rejected with a diagnostic. A local `ignore` setting and the work tree change nothing. | `test_submodules.py` and `test_consistency.py`. `test_check_layout.py` runs the script on the index and on a commit, and `test_check_integration.py` with an invalid `.gitmodules`. |
| Checkout selection | The existing scenario and the isolated remote checkout scenario each resolve exactly the managed repositories that `HEAD` pins, never the index. The existing scenario reports an uninitialized or missing submodule and never initializes one. | `test_selection.py`. `test_check_integration.py` checks that both scenarios report the same evidence for the same pins, and `test_workspace_end_to_end.py` that full integration names every uninitialized submodule and initializes none. |
| Verification | A checkout with the wrong `origin`, uncommitted changes, or a revision other than the pinned one fails, and the failure names the repository and the reason. | `test_verification.py`, also for hidden changes and failing Git commands, and `test_check_integration.py`. |
| Non-destructive behavior | A snapshot before and after shows that no submodule checkout or remote was changed, including on failure, and that no hook or file system monitor from the configuration ran. | `test_selection.py`, `test_verification.py`, `test_provenance.py`, and `test_check_integration.py`. |
| Cleanup | The remote scenario removes its temporary directory after success and failure, including read-only files and links, and names the directory if it cannot be removed. | `test_selection.py`. `test_check_integration.py` points the system temporary directory of the script into the test directory and checks that it is empty after every run. |
| Reports | A report records the workspace revision as execution identity and the actual revision of each repository, follows the [report format](integration.md#report-format) for both scenarios and for failed runs, is deterministic, and contains no absolute path or credential. | `test_provenance.py` and `test_check_integration.py`. |
| Offline | No test contacts a server. | `test_support.py`. `test_run_full_integration.py` runs the remote scenario with the default HTTPS transport, which the isolated Git refuses before it connects. |

Every report that these tests produce is also checked with
`report_violations()` from `tests/support.py`. It encodes the documented
report format independently of `scripts/opentlv_workspace/provenance.py`:
the keys and their order, the values, the order of the checks, and the
agreement between the status of the run, the status of each entry, its
checks, and the listed problems. A change to the report that the
documentation does not describe therefore fails the suite.
`tests/test_support.py` tests the check itself with valid and broken
reports.

These tests follow the [fixture conventions](#fixture-conventions): pinned
revisions are commits of fixture repositories created with
`make_checkout()` and `make_remote()`, and remote checkouts are fetched from
local bare repositories. They never fetch the real OpenTLV repositories,
so the suite stays offline.

[Full integration](integration.md#full-integration), the first part of
[#10], has four test modules. Every aggregated report that they produce is
checked with `full_report_violations()` from `tests/support.py`, which
encodes the documented [aggregated report](integration.md#aggregated-report)
format independently of `scripts/opentlv_workspace/full_report.py`:

| Area | Required coverage | Tests |
| --- | --- | --- |
| Scenario orchestration | Both scenarios run in order, each with its own report, and a failed scenario neither stops nor changes the other. Each rule that rejects evidence, including a passed report with a failed check and matching reports that miss a pinned repository, each difference between the reports, and pins that cannot be resolved fail the run. | `test_full_integration.py` runs the orchestration against a fake check that writes chosen reports and exit statuses. |
| End to end | Passing scenarios, a failed existing or remote scenario, a dirty workspace, an invalid `.gitmodules`, and reports that cannot be written give the documented exit status and outcomes. A passed, failed, and unavailable Core smoke with the fake CMake gives the documented exit status and coverage, and an aggregated report of an earlier run that cannot be removed stops the run. Repeated runs replace a stale report and write the same reports and the same aggregated report except for its durations, and no checkout or remote changes. | `test_run_full_integration.py` runs `scripts/run_full_integration.py` against the pinned fixtures and the fake CMake and checks every report with `report_violations()`, `smoke_report_violations()`, and `full_report_violations()`. |
| Coverage | Every managed repository has a runtime contract, and only Core has a runtime check. A scenario counts as verifying a checkout only with accepted evidence and a verified entry at the pin, a repository without a contract fails the run, and Core gets runtime coverage only from an accepted passed smoke on a checkout that both scenarios verified. | `test_coverage.py` checks the contracts against the real `.gitmodules`. `test_full_integration.py` checks the coverage of fake reports. |
| Core smoke evidence | A requested smoke runs once after both scenarios, also after they fail, and its old report is removed first. Passed, failed, and unavailable reports in the documented format are accepted with the matching exit status. A missing, unreadable, malformed, or contradictory report, another scenario, a Core checkout other than the pin, and a workspace revision other than that of the scenarios are rejected, and only a passed smoke lets the run pass. | `test_full_integration.py` runs the orchestration against a fake smoke and checks fixture smoke reports with `smoke_report_violations()`. |
| Aggregated report | Passing runs with and without the smoke, failed, rejected, unavailable, and stale evidence, unresolved pins, and runs that did not start give the documented status, runs, actual revisions, coverage, and problems. A rejected report is named but contributes nothing else, paths are redacted, and the same evidence gives the same report except for the durations. | `test_full_report.py`, and `test_support.py` for `full_report_violations()` itself. |
| Community checkout | A community checkout of another repository fails full integration while Core still passes; the other checkout failures take the same verification path, which `test_verification.py` covers. A pinned community commit with scripts, a workflow, build files, and hooks that the submodule's Git configuration runs leaves no trace of running, and no checkout changes. | `test_run_full_integration.py` |

The [Core smoke](integration.md#core-smoke) has two test modules. They run
the smoke against a fake CMake and CTest from `make_fake_cmake()` and
`fake_toolchain_commands()` in `tests/support.py`, which act on the paths
that the smoke passes and can be told to fail, hang, change the source,
list other tests, print other output, or report another package. Every
report that they produce is checked with `smoke_report_violations()`,
which encodes the documented [smoke report](integration.md#smoke-report)
format independently of `scripts/opentlv_workspace/core_smoke.py`.

| Area | Required coverage | Tests |
| --- | --- | --- |
| Commands and toolchain | The steps run the documented Core README commands in order, in the documented directories, without variables that select another package or installation. CMake is found on `PATH` or with `--cmake`, CTest must be next to it, and a CMake older than 3.15 or without a version is rejected. | `test_core_smoke.py` |
| Fail-closed steps | A failed, hung, or unstartable command, a package found outside the installation prefix, a missing or extra example test, a failing example, and wrong example output each fail their step, and the steps after it do not run. | `test_core_smoke.py` |
| Evidence | Both scenarios pass with a verified Core checkout and leave it unchanged. An uninitialized or moved submodule is never built, a step that changes the source fails the smoke, a dirty workspace fails it while the steps still run, submodules without a Core pin fail, and missing CMake gives `unavailable` only when every check passed. Repeated runs write the same report, every temporary directory is removed, and no report or log contains an absolute path of the test. | `test_core_smoke.py` |
| End to end | A passing smoke exits with `0`, a failed step with `1` and the end of the step's log, a usage error with `2`, and missing CMake with `3`. A report that cannot be written exits with `1`, and the default output is under the ignored `build/` directory. | `test_run_core_smoke.py` runs `scripts/run_core_smoke.py` against the pinned fixtures and the fake CMake. |

The workspace as a whole has one end-to-end test module. It serves a
fixture remote for every repository of the real `.gitmodules`:

| Area | Required coverage | Tests |
| --- | --- | --- |
| End to end | A host commit that pins every managed repository passes the layout check of the commit, initializes its submodules at the pins with the host left clean, passes Full integration in both scenarios, and gets a release snapshot that records each pin and its checkout coverage. Without initialized submodules, only the existing scenario fails, every submodule is named with the command that initializes it, and none is initialized. | `test_workspace_end_to_end.py` runs the scripts in the order of the hosted workflow. |

The [release snapshot](integration.md#release-snapshot) of [#96] has two
test modules. Their aggregated reports are written out from the documented
format and checked with `full_report_violations()`, and the expected
snapshot is written out in the test instead of built by the code:

| Area | Required coverage | Tests |
| --- | --- | --- |
| Evidence | Passed reports with and without the smoke, from any platform, transport, and durations, and reports that full integration writes are accepted. A failed run, another workspace revision, tampered, missing, repeated, or reordered pins, a scenario or smoke that did not pass, incomplete coverage, an unknown contract, listed problems, another schema or version, unknown or missing keys, a repeated JSON key, NaN, and malformed options, platforms, or durations are rejected. | `test_snapshot.py` |
| Generation | The snapshot binds the candidate revision, its pins, and the digest of each report. The same candidate and reports give the same bytes from another clone and in any order, and only the digest changes for a new report. A wrong `--revision`, a dirty candidate, changed or invalid pins, no, repeated, or ambiguous reports, missing Git, and an output that is a tracked file, also in `build/`, an untracked path, the Git directory, the checkout, or an evidence file write no snapshot, and the candidate checkout does not change. An ignored output and one outside the checkout are accepted. | `test_snapshot.py` |
| Verification | A generated snapshot verifies. A tampered pin, workspace revision, digest, coverage, or key, other evidence, a moved candidate, and an unreadable, malformed, other-version, or non-canonical snapshot fail, and the candidate checkout does not change. | `test_snapshot.py` |
| End to end | `generate` writes the default snapshot under the ignored `build/` directory, again with the same bytes, and `verify` accepts it. A wrong revision and `--output .gitmodules` or `--output README.md` write nothing and leave the checkout unchanged, an unwritable output and a tampered snapshot exit with `1`, and usage errors with `2`. | `test_release_snapshot.py` runs `scripts/release_snapshot.py` against a fixture candidate. |

The [release gate](ci.md#release-gate) of [#97] has two test modules. Its
fixture evidence is the six artifacts of a release run, written out from
the documented report formats, and the GitHub API records of the run, its
jobs, and its artifacts as GitHub writes them. The gate checks every report
with the same independent oracles of `tests/support.py`, so the oracles
guard released evidence as well as the tests:

| Area | Required coverage | Tests |
| --- | --- | --- |
| Run identity | The release run of the candidate is accepted. Another run ID, also as text, another workflow file, event, branch, commit, repository, and a missing head repository are each rejected. | `test_release_gate.py` |
| Jobs | Passed jobs of both runs on every platform are accepted while the gate itself is still running. A failed, cancelled, skipped, unfinished, missing, or repeated job, a job at another commit or of another run, an incomplete list, and a malformed list are rejected. | `test_release_gate.py` |
| Artifacts | The six artifacts of the run are accepted, and artifacts with other names are not judged. A missing, expired, or repeated artifact, one of another run or commit, an artifact named like a manual Full integration run, and an incomplete list are rejected. | `test_release_gate.py` |
| Reports | Complete evidence gives one snapshot per run, each equal to the snapshot of its three reports, and changes neither the candidate nor the evidence. A candidate at another revision, unreadable or ambiguous API records, reports of another revision, stale pins, missing and unexpected artifact directories, missing, malformed, or undocumented reports, failed scenario and smoke reports, reports of another platform or smoke scenario, smoke evidence on macOS, and a snapshot output that would change the checkout give no snapshot. | `test_release_gate.py` |
| Workflows | The platforms, job names, and artifact names that the gate expects are those of the Full integration and Release workflow files. | `test_release_gate.py` |
| End to end | A passing gate writes both snapshots under the ignored `build/` directory, and `scripts/release_snapshot.py verify` accepts each with the reports of its run. A failed job, another candidate, and an unwritable output exit with `1` and write nothing, and usage errors exit with `2`. | `test_release_gate.py` in `tests/` runs `scripts/release_gate.py` against a fixture candidate. |

The Full integration and Release workflows themselves are not run by the
suite. The [workflow analyzers](ci.md#workflow-analyzers) check them, and
their hosted runs are their validation.

### Limits of the offline tests

The fixtures stand in for GitHub and the managed repositories, so the
suite does not exercise:

- **HTTPS and real servers.** Remote checkouts are fetched over a fake SSH
  command from local bare repositories that allow fetching any reachable
  commit, as GitHub does. HTTPS fetches, credentials, proxies, and the
  server's actual fetch-by-SHA support are not exercised. The
  [Full integration workflow](ci.md#full-integration) checks the real pins
  against GitHub.
- **Repository content.** Each fixture repository holds one commit with
  one file. Large fetches, long paths on Windows, Git LFS, submodule
  content, and line-ending conversion of the managed repositories are not
  exercised. Time limits are tested with a mocked command, not with a slow
  server.
- **CMake, compilers, and Core.** The smoke tests use a fake CMake and
  CTest that build nothing, so they show how the smoke runs and judges
  the steps, not that Core builds. Real builds of the pinned Core revision
  are recorded in the
  [Core smoke validation](integration.md#platforms-and-validation).
- **Other Git versions and object formats.** The suite runs with the Git
  of each platform, recorded in the [validation record](#validation-record).
  SHA-256 object names are rejected by pin validation, and SHA-256
  repositories are never created.

## Hosted CI

The `Tests` workflow runs this suite with `scripts/run_tests.py` on a
hosted Ubuntu 24.04 runner with CPython 3.11, the supported minimum, and
fails on an unexpected skip. It runs for pull requests to `main`, pushes to
`main`, and on demand, and for pull requests to and pushes to the
[temporary `develop` branch](ci.md#temporary-develop-branch). See
[regression tests](ci.md#regression-tests) for the commands and
[required checks](governance.md#required-checks) for the merge gate. Pull
requests record their local commands and results separately from hosted
CI results.

### Tested platforms and Python releases

Routine CI is a Linux regression check, not a cross-platform one. Each kind
of run covers this:

| Run | Platforms | CPython | What it shows |
| --- | --- | --- | --- |
| `tests` job, on every pull request and push | Ubuntu 24.04 x86-64 | 3.11 | The whole suite passes, with only the Linux [expected skips](#expected-skips) |
| [Full integration](ci.md#full-integration), on demand and for each release | Ubuntu 24.04 and Windows Server 2022 x86-64, macOS 15 arm64 | 3.11 | The scripts verify and report the real pins on each platform, and Core builds on Linux and Windows. The suite does not run |
| Local runs, recorded in the [validation record](#local-runs) | Whatever the contributor runs | Whatever the contributor runs | The suite passes there, including the tests that run only on that platform |

The suite still contains the tests for Windows and macOS behavior listed in
[platform assumptions](#platform-assumptions). In CI they either do not
apply or are skipped on Linux, so they run only in local runs on those
platforms. The same holds for CPython 3.12 and newer. A pull request that
changes Git discovery, checkout inspection, path handling, or another
platform-specific part records a local run on each affected platform.

## Prerequisites

- A supported CPython release.
- Git on `PATH`. With plain `unittest` discovery, the tests that require Git
  skip with `Git is not installed` if Git is missing. `scripts/run_tests.py`
  fails before discovery when Git is missing.
- No network access. The tests create every repository and remote in a
  temporary directory, ignore the contributor's Git configuration and
  `GIT_*` variables, and refuse remotes other than local paths. See
  [run the local checks](development.md#run-the-local-checks).

## Platform assumptions

The tests and the code under test handle these platform differences. CI
runs the suite on Linux only, so the Windows and macOS rows are tested only
in local runs on those platforms; see
[tested platforms and Python releases](#tested-platforms-and-python-releases).

| Area | Behavior | Where it is tested |
| --- | --- | --- |
| Git executable name | `git.exe` on Windows, `git` elsewhere | `test_git.py`, with every platform name |
| `PATH` entries | Windows strips surrounding double quotes from an entry. Elsewhere a quoted entry is not an absolute directory and is ignored | `test_git.py`, one test per platform |
| Execute permission | Linux and macOS require the execute bit. Windows has none, so any regular file named `git.exe` qualifies | `test_git.py`, on Linux and macOS only |
| Symbolic links | A checkout path that is a symbolic link is reported as an alias | `test_checkouts.py`. On Windows the test runs only if the account may create symbolic links |
| Junctions | A Windows directory junction is reported as an alias | `test_checkouts.py`, on Windows only |
| Case-insensitive file systems | A checkout whose name differs from its submodule path only in case is reported as a conflict where the file system finds it, and as missing where it does not | `test_checkouts.py` checks whichever applies. The default file systems of Windows and macOS are case-insensitive; Linux file systems are usually case-sensitive |
| Removing temporary checkouts | Git writes pack files read-only, which Windows refuses to delete until they are made writable. Links inside the directory are removed without following them | `test_selection.py`. The link test uses a symbolic link, or a directory junction on Windows without the symbolic link privilege |
| Temporary directory aliases | On macOS, the temporary directory is under `/var`, a symbolic link to `/private/var`. Tests resolve their temporary directory before use, so it is not mistaken for an alias | Every test that inspects checkouts |
| Line endings and encoding | Fixtures are written as UTF-8 with LF line endings, and Git output is read as UTF-8 | `tests/support.py` |
| Fake SSH command and Git hook | Both run through Git, which on Windows uses its bundled shell, so the same fixtures work on every platform | `test_selection.py`, `test_support.py` |

## Expected skips

A test is skipped only for the reasons below. The reason in the table is
the one `unittest -v` prints. `scripts/run_tests.py` enforces this table
through `EXPECTED_SKIPS` in `scripts/opentlv_workspace/skips.py`; update
both together.

| Test | Skipped on | Reason |
| --- | --- | --- |
| `test_checkouts.InspectCheckoutTest.test_junction` | Linux, macOS | `junctions exist only on Windows` |
| `test_git.FindGitTest.test_quoted_path_entry_on_windows` | Linux, macOS | `PATH quoting is Windows only` |
| `test_git.FindGitTest.test_quoted_path_entry_is_not_absolute_elsewhere` | Windows | `Windows strips quotes from PATH` |
| `test_git.FindGitTest.test_skips_file_without_execute_permission` | Windows | `Windows has no execute permission bit` |
| `test_git.FindGitTest.test_explicit_path_without_execute_permission` | Windows | `Windows has no execute permission bit` |
| `test_checkouts.InspectCheckoutTest.test_symbolic_link` | Windows without the symbolic link privilege | `cannot create symbolic links: ...` |
| `test_checkouts.InspectCheckoutTest.test_dangling_symbolic_link` | Windows without the symbolic link privilege | `cannot create symbolic links: ...` |
| Every test that runs Git | Any platform without Git | `Git is not installed`. `scripts/run_tests.py` treats this skip as a failure and requires Git |

Windows grants the symbolic link privilege to administrators and, with
[Developer Mode] enabled, to every account. Without it, both symbolic link
tests are skipped, so a typical Windows run reports five skips and a Linux
run reports two.

## Validation record

### Local runs

Each run used `python scripts/run_tests.py --python <version>`, offline,
from a checkout that contains this document. The suite has 509 tests.

| Date | Platform | Python | Git | Result |
| --- | --- | --- | --- | --- |
| 2026-12-13 | Windows 10 22H2 (10.0.19045), x86-64, NTFS | CPython 3.11.9 | 2.56.1.windows.2 | 504 passed, 5 skipped as expected |
| 2026-12-13 | Ubuntu 26.04.1 LTS on WSL 2, x86-64, tmpfs temporary directory | CPython 3.14.4 | 2.53.0 | 507 passed, 2 skipped as expected |
| 2026-12-13 | Windows 10 22H2 (10.0.19045), x86-64, NTFS | CPython 3.15.2 | 2.56.1.windows.2 | 511 passed, 5 skipped as expected |
| 2026-12-13 | Ubuntu 26.04.1 LTS on WSL 2, x86-64, tmpfs temporary directory | CPython 3.14.4 | 2.53.0 | 514 passed, 2 skipped as expected |
| 2026-12-09 | Windows 10 22H2 (10.0.19045), x86-64, NTFS | CPython 3.11.9 | 2.56.1.windows.1 | 614 passed, 5 skipped as expected |
| 2026-12-09 | Windows 10 22H2 (10.0.19045), x86-64, NTFS | CPython 3.14.10 | 2.56.1.windows.1 | 614 passed, 5 skipped as expected |
| 2026-12-09 | Ubuntu 26.04.1 LTS on WSL 2, x86-64, tmpfs temporary directory | CPython 3.14.4 | 2.53.0 | 617 passed, 2 skipped as expected |
| 2026-12-09 | Windows 10 22H2 (10.0.19045), x86-64, NTFS | CPython 3.11.9 | 2.56.1.windows.1 | 585 passed, 5 skipped as expected |
| 2026-12-09 | Windows 10 22H2 (10.0.19045), x86-64, NTFS | CPython 3.14.10 | 2.56.1.windows.1 | 585 passed, 5 skipped as expected |
| 2026-12-09 | Ubuntu 26.04.1 LTS on WSL 2, x86-64, tmpfs temporary directory | CPython 3.14.4 | 2.53.0 | 588 passed, 2 skipped as expected |
| 2026-12-09 | Windows 10 22H2 (10.0.19045), x86-64, NTFS | CPython 3.14.10 | 2.56.1.windows.1 | 549 passed, 5 skipped as expected |
| 2026-12-09 | Ubuntu 26.04.1 LTS on WSL 2, x86-64, tmpfs temporary directory | CPython 3.14.4 | 2.53.0 | 552 passed, 2 skipped as expected |
| 2026-12-08 | Windows 10 22H2 (10.0.19045), x86-64, NTFS | CPython 3.11.9 | 2.56.1.windows.1 | 559 passed, 5 skipped as expected |
| 2026-12-07 | Windows 10 22H2 (10.0.19045), x86-64, NTFS | CPython 3.15.2 | 2.56.1.windows.1 | 474 passed, 5 skipped as expected |
| 2026-12-07 | Windows 10 22H2 (10.0.19045), x86-64, NTFS | CPython 3.11.9 | 2.56.1.windows.1 | 474 passed, 5 skipped as expected |
| 2026-12-07 | Ubuntu 26.04.1 LTS on WSL 2, x86-64, tmpfs temporary directory | CPython 3.14.4 | 2.53.0 | 477 passed, 2 skipped as expected |
| 2026-12-04 | Windows 10 22H2 (10.0.19045), x86-64, NTFS | CPython 3.11.9 | 2.56.1.windows.1 | 372 passed, 5 skipped as expected |
| 2026-12-04 | Windows 10 22H2 (10.0.19045), x86-64, NTFS | CPython 3.14.10 | 2.56.1.windows.1 | 372 passed, 5 skipped as expected |
| 2026-12-04 | Windows 10 22H2 (10.0.19045), x86-64, NTFS | CPython 3.15.2 | 2.56.1.windows.1 | 372 passed, 5 skipped as expected |
| 2026-12-04 | Ubuntu 26.04.1 LTS on WSL 2, x86-64, tmpfs temporary directory | CPython 3.14.4 | 2.53.0 | 375 passed, 2 skipped as expected |
| 2026-12-03 | Windows 10 22H2 (10.0.19045), x86-64, NTFS | CPython 3.11.9 | 2.56.1.windows.1 | 210 passed, 5 skipped as expected |
| 2026-12-03 | Windows 10 22H2 (10.0.19045), x86-64, NTFS | CPython 3.14.10 | 2.56.1.windows.1 | 210 passed, 5 skipped as expected |
| 2026-12-03 | Windows 10 22H2 (10.0.19045), x86-64, NTFS | CPython 3.15.2 | 2.56.1.windows.1 | 210 passed, 5 skipped as expected |
| 2026-12-03 | Ubuntu 26.04.1 LTS on WSL 2, x86-64, tmpfs temporary directory | CPython 3.11.18 | 2.53.0 | 213 passed, 2 skipped as expected |
| 2026-12-03 | Ubuntu 26.04.1 LTS on WSL 2, x86-64, tmpfs temporary directory | CPython 3.14.4 | 2.53.0 | 213 passed, 2 skipped as expected |

The Windows runs had no symbolic link privilege, so the symbolic link
tests ran only on Linux. On Linux the checkout was on the Windows drive and
the test fixtures in the Linux temporary directory `/tmp`, a tmpfs. The
first two rows of 2026-12-13 record the current suite; the Linux row was
run without `--python`, from a checkout on the Linux file system. The other rows of 2026-12-13 record the earlier
suite of 516 tests, run without `--python`; on the same Linux system it
took about 68 seconds before and after the change to 509 tests. Of
the rows of 2026-12-09, the first three record the earlier suite of 619
tests, the fourth to sixth the suite of 590 tests, and the last two the
suite of 554 tests, the
row of 2026-12-08 records the earlier suite of 564 tests, the rows of
2026-12-07 the suite of 479 tests, the rows of 2026-12-04 the suite of
377 tests, and the rows of 2026-12-03 the suite of 215 tests; CPython 3.11
was no longer installed on the Linux system on 2026-12-04.

### Hosted runs

The [`tests` job](ci.md#regression-tests) runs the suite on Ubuntu 24.04
with CPython 3.11 on each pull request and each push to `main` or
`develop`. Its log records the exact platform, Python, and Git versions and
every skip. Record here the first run after the job changes.

| Date | Run | Commit | Tests | Result |
| --- | --- | --- | --- | --- |
| 2026-12-13 | [Tests #49169601309] | `2370549`, pull request #125 | 509 | First run of the single `tests` job: 1 job, passed on the first attempt in 40 seconds |
| 2026-12-13 | [Tests #49127600065] | `ca3d357`, push to `develop` | 516 | Last run of the former matrix: all 15 combinations and the aggregate `tests` check passed on the second attempt. In the first attempt, two `macos-15` jobs were cancelled without steps because no runner acquired them; see [runner capacity](ci.md#runner-capacity) |
| 2026-12-04 | [Tests #47322357276] | `d13588d`, push to `main` | 362 | Former matrix: all 15 combinations and the aggregate `tests` check passed on the first attempt |

The former matrix ran `windows-2025`, `ubuntu-24.04`, and `macos-15` with
CPython 3.11, 3.12, 3.13, 3.14, and 3.15. Its last run, at `ca3d357`, shows
that the suite of 516 tests passed on every combination. The pull request
run of the same changes, [Tests #49126546823] at `83245fa`, also passed all
15 combinations. The suite of 509 tests has not run on Windows Server,
macOS, or CPython 3.12 to 3.15 in CI.

### Not yet verified

These combinations have not been confirmed. They are expected to work,
because the code uses only the standard library and handles the differences
above, but they are not validated:

| Combination | Gap | Follow-up |
| --- | --- | --- |
| Windows with the symbolic link privilege | Symbolic link tests were skipped locally on Windows; junctions were tested. Hosted CI no longer runs the suite on Windows | Run the suite locally on Windows with Developer Mode enabled and record it in [local runs](#local-runs) |
| macOS after the change to 509 tests | The suite last ran on macOS in the former matrix, at `ca3d357` with 516 tests on 2026-12-13. macOS now gets only Full integration | Run the suite locally on macOS and record it in [local runs](#local-runs) |

Remove a gap once a passing run is recorded for it. Record a new local row
when the suite is run on a platform or Python version that the `tests` job
does not cover.

[Developer Mode]: https://learn.microsoft.com/windows/apps/get-started/enable-your-device-for-development
[Tests #47322357276]: https://github.com/OpenTLV/opentlv-workspace/actions/runs/47322357276
[Tests #49126546823]: https://github.com/OpenTLV/opentlv-workspace/actions/runs/49126546823
[Tests #49127600065]: https://github.com/OpenTLV/opentlv-workspace/actions/runs/49127600065
[Tests #49169601309]: https://github.com/OpenTLV/opentlv-workspace/actions/runs/49169601309
[#9]: https://github.com/OpenTLV/opentlv-workspace/issues/9
[#10]: https://github.com/OpenTLV/opentlv-workspace/issues/10
[#96]: https://github.com/OpenTLV/opentlv-workspace/issues/96
[#97]: https://github.com/OpenTLV/opentlv-workspace/issues/97
[#112]: https://github.com/OpenTLV/opentlv-workspace/issues/112
