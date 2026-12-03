<!--
SPDX-FileCopyrightText: 2026 Marek Cingel
SPDX-License-Identifier: MIT
-->

# Continuous integration

This document describes the GitHub Actions workflows of the workspace, what
each one checks, how their security is restricted, and how to reproduce
them locally. The workflows run only workspace-owned checks. They never
clone, build, or test a managed repository.

## Workflows

| Workflow | File | Triggers | Job (check name) | Checks |
| --- | --- | --- | --- | --- |
| PR | `.github/workflows/pr.yml` | Pull requests targeting `main`, manual dispatch | `quality` | Installs the hash-locked contributor tools, runs `pip check`, and runs every pre-commit hook on all files |
| Main | `.github/workflows/main.yml` | Pushes to `main`, manual dispatch | `smoke` | Runs the inventory check and the offline workspace tests with no contributor tools |

Both jobs run on GitHub-hosted Ubuntu 24.04 x86-64 runners with CPython
3.11, the [supported minimum](layout.md#python-support).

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
would make. The hooks include the inventory check and the workspace tests,
so the PR job covers everything the Main job checks.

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

## Check names

The job names `quality` and `smoke` are the check names that GitHub
reports. Keep them stable: renaming a job changes the check name and breaks
any ruleset that requires it. Required status checks are not active yet;
the [governance record](governance.md#merging-to-main) describes the
current rules for `main`.

## Failure propagation

A failing check fails its job, and a failing job fails the workflow run:

- Every `run` step uses `bash` with `-e` and `-o pipefail`, set through
  `defaults.run.shell`, so the first failing command ends the step with
  its exit status.
- No step uses `continue-on-error`, and no command masks an exit status.
- pre-commit exits with a non-zero status when any hook fails or modifies a
  file. `unittest` exits with a non-zero status when a test fails or errors,
  and `scripts/check_inventory.py` when it reports a violation.

## Security controls

| Control | Setting |
| --- | --- |
| Token permissions | `contents: read` at the workflow level; no job requests more, and no job uses OIDC or secrets |
| Checkout credentials | `persist-credentials: false`, so later steps cannot use the token |
| Checked-out commit | `ref: ${{ github.sha }}`, the exact commit that triggered the run |
| Action pins | `actions/checkout` and `actions/setup-python` pinned to full commit SHAs, with the release tag in a comment |
| Untrusted input | No pull request title, body, branch name, or other event value is expanded into a shell command |
| Triggers | `pull_request` runs contributor code without secrets or write access; `pull_request_target` and `workflow_run` are not used |
| Timeouts | Ten minutes per job |
| Concurrency | A new push to a pull request cancels the older PR run. Main runs are grouped by commit and never cancelled, so every commit merged to `main` is checked |
| Runners and caches | GitHub-hosted ephemeral runners, no dependency cache, and no artifacts shared between jobs |

Keep these controls when changing a workflow. Never expose secrets or a
token with write access to a job that runs pull request code.

### Action pins

| Action | Version | Commit |
| --- | --- | --- |
| `actions/checkout` | v7.0.1 | `3d3c42e5aac5ba805825da76410c181273ba90b1` |
| `actions/setup-python` | v7.1.0 | `6d4fd22b20465ccc0f7354476588e8df7c9ca0e0` |

On 2026-12-03, `git ls-remote` showed that each release tag points to the
listed commit. To update an action, review its release notes, verify that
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

- The workflows run only on Linux with Python 3.11. The test matrix for
  the other supported platforms and Python versions is tracked in [#51].
- Workflow security analyzers (actionlint and zizmor) are tracked in
  [#52], and CodeQL and Dependabot in [#53].
- Activating the required checks for `main` is tracked in [#54].
- Integration and release workflows are outside the scope of these
  workflows.

[#51]: https://github.com/OpenTLV/opentlv-workspace/issues/51
[#52]: https://github.com/OpenTLV/opentlv-workspace/issues/52
[#53]: https://github.com/OpenTLV/opentlv-workspace/issues/53
[#54]: https://github.com/OpenTLV/opentlv-workspace/issues/54
