<!--
SPDX-FileCopyrightText: 2026 Marek Cingel
SPDX-License-Identifier: MIT
-->

# Integration manifest

[`integration.toml`](../integration.toml) at the repository root pins each
managed repository to a reviewed commit. Pinned integration verifies
these commits, so two runs from the same workspace revision
use the same component sources. This document defines the file format, the
rules that validation enforces, how the workspace revision is recorded,
which checkouts integration uses, the provenance report that records them,
how full integration checks both scenarios and what coverage it gives each
repository, the Core smoke that builds and runs the pinned Core revision,
the aggregated report that combines their evidence, how to reproduce a
full integration run locally and in CI, the release snapshot that binds a
release candidate to its pins and evidence, and how pins are reviewed and
changed.

The manifest is separate from developer bootstrap. Bootstrap prepares
checkouts on whatever branch a contributor works on and never reads the
manifest. See
[developer bootstrap and pinned integration](bootstrap.md#developer-bootstrap-and-pinned-integration).

## Relationship to the inventory

The [managed repository inventory](inventory.md) decides which repositories
the workspace manages. The manifest decides which commit of each of them
integration uses. It never adds or removes a repository:

- Every inventory entry has exactly one pin.
- Every pin names an inventory entry.
- The manifest lists no checkout directories, remotes, or branches. Those
  come from the inventory and its
  [repository identity](inventory.md#repository-identity) rules.

A change to the inventory therefore changes the manifest in the same pull
request, as described in [changing the inventory](inventory.md#changing-the-inventory).

## File format

The manifest is a [TOML 1.0] document encoded in UTF-8, read with the
standard library `tomllib` module.

The top level has exactly these keys, in this order:

| Key | Type | Rules |
| --- | --- | --- |
| `version` | Integer | Manifest format version. The current version is `1`. |
| `repositories` | Array of tables | One pin per inventory entry. At least one entry. |

Each entry has exactly these keys, in this order, all non-empty strings:

| Key | Meaning | Rules |
| --- | --- | --- |
| `host` | Host name of the Git server | Same rule as the inventory `host`. |
| `owner` | Account or organization that owns the repository | Same rule as the inventory `owner`. |
| `name` | Repository name on the host | Same rule as the inventory `name`. |
| `revision` | The reviewed commit | See [revisions](#revisions). |

Unknown keys, at the top level or in an entry, make the manifest invalid.

## Repository identity

`host`, `owner`, and `name` form the identity of the pinned repository, as
in the inventory. The identity must match an inventory entry, and it must
be written exactly as the inventory writes it, including case. Identities
are still compared case-insensitively to find duplicates and the matching
entry, so `github.com/opentlv/opentlv` is reported as a non-canonical
spelling of `github.com/OpenTLV/opentlv`, not as an unknown repository.

The host repository, `github.com/OpenTLV/opentlv-workspace`, is never
pinned. See [workspace revision](#workspace-revision).

## Revisions

`revision` is the full object name of a commit, written as exactly 40
lowercase hexadecimal digits, as `git rev-parse` prints it. Branches and
tags can move to another commit, so a pin never names one. Validation
rejects:

| Value | Example | Reason |
| --- | --- | --- |
| A branch, tag, or other ref | `main`, `v1.0.0`, `refs/heads/main`, `origin/main`, `HEAD` | Can move |
| A revision expression | `HEAD~1`, `main@{1}`, `<sha>^` | Resolves through a ref or relative to another commit |
| An abbreviated SHA | `e5e5593` | Can become ambiguous, and is not the identity that Git reports |
| An uppercase SHA | `E5E55937…` | Not the form Git prints, so it cannot be compared as text |
| Any other length | 41 to 64 digits | Not a SHA-1 commit name; SHA-256 repositories are not supported |
| The null object ID | `0000…0000` | Names no commit |
| Anything else | `sha1:<sha>`, a SHA with spaces | Malformed |

Validation reads only the host checkout and works offline, so it does not
check that the commit exists or is reachable from the default branch. The
[pin review](#reviewing-and-changing-pins) establishes that. Before
integration uses a checkout, [checkout verification](#checkout-verification)
checks that it is at the pinned commit.

## Workspace revision

The workspace revision is the commit of the host checkout that runs
integration. It identifies the integration run itself: the scripts, the
inventory, and the manifest that were used. It is recorded separately from
the pins, in the [provenance report](#provenance-reports) of each run, and
never written into the manifest. A commit cannot contain its own object
name, and pinning an older workspace commit would describe a different run.

The revision identifies the run only if the host checkout holds exactly
that commit. A run therefore fails if the host checkout is not the root of
a Git work tree, has no commit, has a tracked file marked assume-unchanged
or skip-worktree, or has an uncommitted change or untracked file. Ignored
files, such as reports under `build/`, are allowed.

## Checkout scenarios

Pinned integration uses one checkout of each repository that the manifest
pins, and of no other repository. It selects them in one of two scenarios.
Both resolve the same repositories, in inventory order, with the same
pinned revisions and the same layout, `<directory>/<inventory directory>`;
they differ only in where the checkouts come from.

| Scenario | Checkouts | What it changes |
| --- | --- | --- |
| Sibling | The existing checkouts next to the host checkout, where [bootstrap](bootstrap.md) places them | Nothing |
| Remote | Fresh checkouts of the pinned commits in a new temporary directory | Only that directory, which is removed afterwards |

Both scenarios accept a checkout only if it passes the same
[checkout verification](#checkout-verification). The scenarios are
implemented in `scripts/opentlv_workspace/selection.py`.
`scripts/check_integration.py` runs either of them and writes a
[provenance report](#provenance-reports), and
`scripts/run_full_integration.py` runs both in
[full integration](#full-integration). Neither builds a component;
`scripts/run_core_smoke.py` builds and runs the pinned Core revision in
either scenario, as the [Core smoke](#core-smoke) describes, and full
integration can run it after both scenarios.

### Sibling scenario

The sibling scenario uses the contributor's checkouts as they are. Each
path must pass [checkout verification](#checkout-verification), which
includes the read-only rules for
[existing checkouts](inventory.md#existing-checkouts). The scenario never
fetches, pulls, resets, checks out, cleans, or clones, so each checkout
keeps its branch, index, work tree, and uncommitted changes, also when
verification fails.

- A missing checkout is reported, never cloned. Create it with bootstrap,
  create it at the pinned commit with
  [pinned sibling checkouts](#pinned-sibling-checkouts), or use the remote
  scenario.
- A path that is not a usable checkout is reported with the same message
  as in bootstrap.
- A checkout at another commit, or with uncommitted changes or untracked
  files, is reported and left as it is. Bring it to the pinned commit
  yourself, or use the remote scenario.
- Directories next to the host checkout that the inventory does not list
  are ignored.

### Remote scenario

The remote scenario creates a new directory named
`opentlv-integration-<random suffix>` in the system temporary directory,
or in a directory that the caller chooses, and checks out each pinned
commit into `<temporary directory>/<inventory directory>`. For each
repository, in inventory order, it runs:

1. `git init` with an empty template, so that no template files or hooks
   are copied into the new repository.
2. `git config` for the isolation settings: `core.hooksPath` names the
   repository's own hooks directory, which is never created, and automatic
   maintenance, garbage collection, the file system monitor, and submodule
   recursion are turned off. The same settings are also passed with `-c`
   to every command, including `git init`, so no hook or background
   process from the user or system configuration runs for the checkout.
3. `git remote add origin <url>`, with the URL that the
   [repository identity](inventory.md#repository-identity) gives for the
   chosen transport, HTTPS by default.
4. `git fetch --depth=1 --no-tags --no-recurse-submodules origin <revision>`,
   which downloads only the pinned commit and its tree. The server must
   allow fetching a commit by its SHA. GitHub allows it for every commit
   reachable from a branch, which the [pin review](#reviewing-and-changing-pins)
   requires.
5. `git checkout --detach <revision>`, so that no branch is created and
   `HEAD` is the pinned commit.

The result must then pass [checkout verification](#checkout-verification),
like a sibling checkout. A failure is reported for its repository and does
not stop the repositories that follow it.

Every command runs from an argument vector, with no input, with
`GIT_TERMINAL_PROMPT=0` so that Git fails instead of asking for
credentials, without the variables that point Git at another repository,
and within a time limit:

| Commands | Time limit |
| --- | --- |
| `git init`, `git config`, `git remote add` | 30 seconds |
| `git fetch` | 600 seconds |
| `git checkout` | 300 seconds |

A failed command is reported by its name and exit status, and a command
that exceeds its limit by the limit. Neither message repeats the output of
Git, which can contain credentials.

The temporary directory and everything in it are removed when integration
is done with the checkouts, whether it succeeded or failed. Read-only
files, such as Git pack files on Windows, are removed as well, and links
inside the directory are removed without following them. If the directory
cannot be removed, for example because another process still holds a file
in it, the error names it so that it can be removed by hand. If integration
itself failed, its error is kept and the directory is named in a note
attached to it. Each checkout path must be new: if anything already exists
at it, the repository is reported and no Git command runs there. The
scenario writes nothing outside the temporary directory, so the host
checkout and the developer checkouts are never touched.

### Checkout verification

Integration uses a checkout only if it holds exactly the reviewed source
of its repository. Both scenarios apply the same checks, in this order,
and report the first one that fails for each repository:

| Check | Rule | Rejected, for example |
| --- | --- | --- |
| Checkout | The path is an [existing checkout](inventory.md#existing-checkouts) of the repository: a real directory at the root of a Git work tree. | A missing path, a plain directory, a bare repository |
| Origin | The URL of `origin`, after `url.<base>.insteadOf` rewrites, reduces to the [repository identity](inventory.md#repository-identity). The transport does not matter. | No `origin`, a fork, another repository |
| Revision | `HEAD` is the pinned commit, compared by its full object name. Whether `HEAD` is on a branch or detached does not matter. | Another commit, a checkout without a commit |
| Hidden changes | No tracked file is marked assume-unchanged or skip-worktree, because Git does not report changes to such files. | `git update-index --assume-unchanged`, a sparse checkout |
| Clean work tree | `git status` reports no staged or unstaged change, no untracked file in any directory, and no submodule change, whatever the local configuration says. Ignored files are allowed. | An edited, added, or deleted file, an untracked file |

Verification fails closed. A Git command that fails, exceeds its time
limit of 30 seconds, or prints unexpected output makes the checkout
unusable, and the message names the command and its exit status but never
repeats Git's output. A message names the actual commit, the number of
changed and untracked paths with one example path, or the rule that
failed.

Verification never repairs a checkout. It runs only `git rev-parse`,
`git remote`, `git remote get-url`, `git ls-files`, and `git status`,
without network access. The commands of the revision, hidden-change, and
clean-work-tree checks run with `--no-optional-locks`, so that
`git status` does not refresh the index,
with `--no-replace-objects`, so that a replace ref cannot substitute
another tree for the pinned commit, and with `core.fsmonitor=false`, so
that no file system monitor hook or daemon starts. The checkout keeps its
branch, index, work tree, and uncommitted changes whatever the result.
Verification is implemented in `scripts/opentlv_workspace/verification.py`.

## Provenance reports

`scripts/check_integration.py` verifies the checkouts of one scenario and
records what it found in a JSON report, so that a run can be reproduced and
compared with another. It reads only the host checkout and, in the sibling
scenario, the sibling checkouts, and changes neither.

### Running a check

Run it from any directory with the scenario as its argument:

```sh
python scripts/check_integration.py sibling
python scripts/check_integration.py remote
python scripts/check_integration.py remote --transport ssh --report build/integration/remote-ssh.json
```

| Option | Meaning |
| --- | --- |
| `sibling` or `remote` | The [checkout scenario](#checkout-scenarios). |
| `--transport https` or `--transport ssh` | The transport of the remote URLs in the remote scenario. The default is HTTPS. |
| `--report PATH` | Where to write the report. The default is `build/integration/<scenario>.json` in the host checkout, which Git ignores. An existing file is replaced. |
| `--git PATH` | The Git executable. The default is found on the absolute `PATH` directories. |
| `--root PATH` | The host checkout. The default is the checkout of the script. |

The script resolves the [integration manifest](#file-format), checks the
[workspace revision](#workspace-revision), and selects and verifies every
pinned checkout. A problem in one step does not stop the steps that can
still run, so a failed run records as much evidence as it can. It prints
one result per repository and the path of the report, and one `error:`
line on standard error for each problem, with the absolute path of the
checkout so that it can be fixed. The report is written also when a check
fails.

| Exit status | Meaning |
| --- | --- |
| `0` | The workspace revision and every pinned checkout were verified, and the report was written. |
| `1` | A check failed, the plan could not be resolved, the temporary directory could not be created or removed, or the report could not be written. |
| `2` | Usage error. Nothing is checked and no report is written. |

To reproduce a run, check out the workspace revision that its report
records, bring the sibling checkouts to the pinned commits or use the
remote scenario, and run the same command:

```sh
git switch --detach <workspace revision>
python scripts/check_integration.py <scenario>
```

### Report format

The report is a JSON object encoded in UTF-8 with LF line endings. Keys
appear in the order below. A run of the same workspace revision against
the same checkouts writes the same bytes: the report contains no time
stamps, Git versions, temporary directory names, or other values that
change between runs.

| Key | Value |
| --- | --- |
| `schema` | Always `"opentlv-integration-provenance"`. |
| `schema_version` | The report format version. The current version is `1`. |
| `status` | `"passed"` if every check of the workspace and of every pinned repository passed and no other problem was found, otherwise `"failed"`. |
| `scenario` | `"sibling"` or `"remote"`. |
| `workspace` | The [workspace](#workspace-evidence) that ran the check. |
| `repositories` | One [repository entry](#repository-entries) per pin, in inventory order. Empty if the inventory or the manifest is invalid or Git is not found. |
| `problems` | Every problem, in the order it was found, as objects with `source`, `location`, and `message`. `source` names the repository, file, or component, such as `github.com/OpenTLV/opentlv`, `integration.toml`, `host checkout`, `git`, or `temporary directory`. `location` is the path or entry, or `null`. |

#### Workspace evidence

| Key | Value |
| --- | --- |
| `revision` | The commit at `HEAD` of the host checkout, or `null` if it was not read. |
| `status` | `"verified"`, `"failed"`, or `"not-checked"` if Git was not found. |
| `checks` | The outcome of `checkout`, `revision`, `hidden-changes`, and `clean-work-tree`, in this order. |
| `problem` | The problem of the first failed check, or `null`. |

#### Repository entries

| Key | Value |
| --- | --- |
| `directory` | The inventory `directory`, relative to the directory of the checkouts. |
| `expected` | The `repository` identity of the inventory entry and the pinned `revision`. |
| `actual` | The `repository` identity that the URL of `origin` reduces to, and the `revision` at `HEAD`. Each is `null` if it was not read. A mismatched `origin` or another commit is recorded as found. |
| `status` | `"verified"` if every check passed, `"failed"` if a check failed or the remote scenario could not check out the pinned commit, and `"not-checked"` if the checkout was never selected, for example because the temporary directory could not be created. |
| `checks` | The outcome of each [checkout verification](#checkout-verification) check, in its order: `checkout`, `origin`, `revision`, `hidden-changes`, and `clean-work-tree`. |
| `problem` | The problem with the checkout, or `null`. |

Each check is `"passed"`, `"failed"`, or `"not-run"`. The checks stop at the
first failure, so the checks after it are `"not-run"`. A check that did not
run is never reported as passed, and a value that was not read is `null`,
never a guess. A failed report lists at least one problem under
`problems`, and the `problem` of the workspace and of each repository
entry is listed there as well, with the same message. A consumer must
treat a report as successful only if `status` is `"passed"`.

#### Example

A sibling run in which the `opentlv` checkout is at another commit. Only
the entry of that repository is shown:

```json
{
  "schema": "opentlv-integration-provenance",
  "schema_version": 1,
  "status": "failed",
  "scenario": "sibling",
  "workspace": {
    "revision": "0fe5c4f67251828fd137f90cf639b7b2b795eac5",
    "status": "verified",
    "checks": {
      "checkout": "passed",
      "revision": "passed",
      "hidden-changes": "passed",
      "clean-work-tree": "passed"
    },
    "problem": null
  },
  "repositories": [
    {
      "directory": "opentlv",
      "expected": {
        "repository": "github.com/OpenTLV/opentlv",
        "revision": "e5e559376b1063980c60f03342d9ed1d21a201b9"
      },
      "actual": {
        "repository": "github.com/OpenTLV/opentlv",
        "revision": "4b6f0c9e1d2a3b4c5d6e7f8091a2b3c4d5e6f708"
      },
      "status": "failed",
      "checks": {
        "checkout": "passed",
        "origin": "passed",
        "revision": "failed",
        "hidden-changes": "not-run",
        "clean-work-tree": "not-run"
      },
      "problem": "is at 4b6f0c9e1d2a3b4c5d6e7f8091a2b3c4d5e6f708, not at the pinned commit e5e559376b1063980c60f03342d9ed1d21a201b9; integration never moves a checkout. Check out the pinned commit, or use the remote scenario"
    }
  ],
  "problems": [
    {
      "source": "github.com/OpenTLV/opentlv",
      "location": "<checkouts>/opentlv",
      "message": "is at 4b6f0c9e1d2a3b4c5d6e7f8091a2b3c4d5e6f708, not at the pinned commit e5e559376b1063980c60f03342d9ed1d21a201b9; integration never moves a checkout. Check out the pinned commit, or use the remote scenario"
    }
  ]
}
```

### Sensitive data

A report can be published as a CI artifact, so it contains no credentials
and no absolute paths:

- Remotes are recorded only as repository identities, never as URLs, which
  can contain user names and tokens. Messages show a remote only in the
  redacted form of the [checkout verification](#checkout-verification).
- Messages never repeat Git output, except commit names and the paths of
  changed files inside a checkout.
- In every message and location, the host checkout is replaced with
  `<workspace>`, the directory of the checkouts with `<checkouts>`, the
  directory in which the remote scenario creates its temporary directory,
  by default the system temporary directory, with `<temporary>`, and the
  home directory with `~`. Each path is replaced as a whole, so no random
  part of a temporary directory name remains. On Windows the separator
  stays `\`.

The console output is meant for the person who runs the script and keeps
the absolute paths.

### Report versioning

`schema_version` identifies the keys and values in this section. Adding,
removing, or renaming a key, adding a value to `status` or to a check
outcome, or changing what a value means requires a new version. A consumer
rejects a version that it does not support.

## Full integration

`scripts/run_full_integration.py` runs the [check](#running-a-check) of
both checkout scenarios, sibling first and remote second, and accepts the
result only if the evidence of both is complete and consistent. It runs
the existing check and repeats none of its checkout logic, and it states
the [coverage](#coverage) that the run gives each pinned repository. On
request it also runs the [Core smoke](#core-smoke) and judges its report
in the same way. It combines all of this evidence in one
[aggregated report](#aggregated-report). The
[Full integration workflow](ci.md#full-integration) runs it on hosted
runners, and [reproducing full integration](#reproducing-full-integration)
describes how to run the same commands locally.

### Running full integration

Run it from any directory:

```sh
python scripts/run_full_integration.py
python scripts/run_full_integration.py --transport ssh
python scripts/run_full_integration.py --core-smoke remote
```

| Option | Meaning |
| --- | --- |
| `--transport https` or `--transport ssh` | The transport of the remote URLs in the remote scenario and in a remote Core smoke. The default is HTTPS. |
| `--core-smoke sibling` or `--core-smoke remote` | Also run the [Core smoke](#core-smoke) in this [checkout scenario](#checkout-scenarios), after both scenarios. By default the smoke does not run. |
| `--cmake PATH` | The CMake executable of the Core smoke, with CTest next to it. Only with `--core-smoke`. The default is found on the absolute `PATH` directories. |
| `--output DIR` | Where to write the reports. The default is `build/integration/full` in the host checkout, which Git ignores. |
| `--git PATH` | The Git executable. The default is found on the absolute `PATH` directories. |
| `--root PATH` | The host checkout. The default is the checkout of the script. |

Each scenario runs in its own process, with the interpreter that runs the
script and this command:

```sh
python scripts/check_integration.py <scenario> --root <host checkout> --transport <transport> --report <output>/<scenario>.json
```

With `--core-smoke`, the smoke runs last, in its own process, with this
command:

```sh
python scripts/run_core_smoke.py <scenario> --root <host checkout> --transport <transport> --output <output>/core-smoke
```

`--git` is passed on to every command, and `--cmake` to the smoke, when
they are given. The same commands reproduce one scenario or the smoke on
its own. The output of each run appears under a heading such as
`== Scenario 1 of 2: sibling ==` or `== Core smoke: remote ==`. A failed
scenario never stops the next one or the smoke, and no run reads the
report of another, so each keeps its own outcome and report.

One smoke is enough: both scenarios verify the same pinned commit, so the
smoke of either builds the same source. The remote scenario builds a fresh
checkout and needs network access; the sibling scenario builds the
contributor's checkout, which must be at the pin.

Both scenarios check the same host checkout, which must stay free of
untracked files. Choose an `--output` directory outside the host checkout
or one that Git ignores, as it ignores `build/`. Otherwise the remote
scenario finds the report of the sibling scenario and fails the
[workspace revision](#workspace-revision) check.

### Scenario outcomes

Full integration gives each scenario one outcome:

| Outcome | Meaning |
| --- | --- |
| `passed` | The check exited with status `0`, and its report says `passed`. |
| `failed` | The check exited with status `1`, and its report says `failed` and records why. |
| `rejected` | The evidence of the scenario is missing or cannot be trusted. |

Before the first scenario runs, full integration reads the
[inventory](inventory.md) and the manifest of the host checkout, with the
same validation as the check, to learn which repositories and revisions a
complete report must list. If they are invalid, the scenarios still run
and leave their reports, but no report can pass, and the run fails.

Before a scenario runs, its report from an earlier run is removed, so a
check that writes no report is never credited with an old one. If the old
report cannot be removed, the scenario is rejected and not run.

The evidence of a scenario is rejected if:

- The check cannot be started, or exits with a status other than `0` or
  `1`.
- It writes no report, or the report is not a JSON object encoded in UTF-8.
- The `schema` or `schema_version` of the report is not the one this
  document describes, or a value that these rules read is missing or has
  the wrong type.
- The report names another scenario, or its `status` is neither
  `"passed"` nor `"failed"`.
- The `checks` of the workspace or of a repository do not list the
  documented checks in their order, or an outcome is not `"passed"`,
  `"failed"`, or `"not-run"`.
- The `status` does not match the exit status.
- The report says `"passed"`, but the workspace or a repository is not
  `"verified"`, one of their checks is not `"passed"`, the actual
  repository or revision of a repository differs from the expected one, no
  workspace revision or no repository is recorded, or a problem is listed.
- The report says `"passed"`, but the pins of the host checkout could not
  be read.
- The report lists repositories, or says `"passed"`, but its repositories
  and their expected revisions are not exactly the pins of the manifest,
  once each and in inventory order. A report that says `"failed"` may list
  no repository, because the check lists none when it cannot resolve its
  plan.
- The report says `"failed"` but lists no problem.
- An entry of `problems` is not an object with a `source` and a `message`
  string and a `location` string or `null`, or the actual revision of a
  repository is neither `null` nor a full commit name. Full integration
  copies these values into the [aggregated report](#aggregated-report).

Because each report is compared with the manifest, two reports that miss
the same repository cannot pass by agreeing with each other. The reports
that are not rejected must also record the same workspace revision and the
same pinned repositories and revisions. A difference fails the run as a
problem across the scenarios.

### Core smoke outcome

With `--core-smoke`, full integration gives the smoke one outcome:

| Outcome | Meaning |
| --- | --- |
| `passed` | The smoke exited with status `0`, and its report says `passed`. |
| `failed` | The smoke exited with status `1`, and its report says `failed` and records why. |
| `unavailable` | The smoke exited with status `3`, and its report says `unavailable`: the checks passed, but no CMake could run the smoke. |
| `rejected` | The evidence of the smoke is missing or cannot be trusted. |
| `not-requested` | `--core-smoke` was not given, so the smoke did not run. |

Only `passed` and `not-requested` let the run pass. An unavailable smoke
fails the run: it was asked for runtime coverage and obtained none, which
is never success.

As for a scenario, the report of an earlier smoke, `core-smoke/report.json`
in the output directory, is removed first, and the smoke is rejected and
not run if it cannot be removed. The evidence of the smoke is rejected if:

- The smoke cannot be started, or exits with a status other than `0`, `1`,
  or `3`.
- It writes no report, or the report is not a JSON object encoded in UTF-8.
- The `schema` or `schema_version` of the report is not the
  [smoke report](#smoke-report) version that this document describes, or a
  value that these rules read is missing or has the wrong type: the
  workspace and the repository entry as in a provenance report, every step
  by its name in the documented order with an outcome of `"passed"`,
  `"failed"`, or `"not-run"` and an integer or `null` exit status,
  `source_unchanged` as `true`, `false`, or `null`, and `problems` as in a
  provenance report.
- The report names another scenario than `--core-smoke`, or its `status`
  is not `"passed"`, `"failed"`, or `"unavailable"`.
- The `status` does not match the exit status: `0` for `"passed"`, `1` for
  `"failed"`, and `3` for `"unavailable"`.
- The report says `"passed"` or `"unavailable"`, but the workspace is not
  verified with a recorded revision, or no Core checkout is recorded, or it
  is not verified at its pin with every check passed, or the pins of the
  host checkout could not be read.
- The report says `"passed"`, but a step did not pass, `source_unchanged`
  is not `true`, or a problem is listed.
- The report says `"unavailable"`, but a step ran, `source_unchanged` is
  not `null`, or the problems are not exactly the one problem with the
  source `cmake`.
- The report says `"failed"` but lists no problem.
- The report records a Core checkout, but its directory, repository, or
  pinned revision is not the Core pin of the manifest, or the manifest pins
  no Core repository.

An accepted smoke report must also record the workspace revision that the
accepted provenance reports record. A smoke report from another workspace
revision is stale, and the difference fails the run as a problem across
the runs.

### Full integration result

The script prints the outcome of each scenario and of the smoke with the
exit status of its run and the path of its report, the
[coverage](#coverage), and one `error:` line on standard error for each
rejected piece of evidence, each difference, and each problem with the
pins. It then writes the [aggregated report](#aggregated-report) and prints
its path.

| Exit status | Meaning |
| --- | --- |
| `0` | Both scenarios passed, a requested Core smoke passed, all evidence was accepted and agrees, every pinned repository has a known [runtime contract](#coverage), and the aggregated report was written. |
| `1` | A scenario or the smoke failed, the smoke was unavailable, evidence was rejected, the reports disagree, the pins cannot be resolved, a pinned repository has no known runtime contract, or the aggregated report could not be removed before the run or written after it. |
| `2` | Usage error, including `--cmake` without `--core-smoke`. Nothing runs, and no report is written or removed. |

### Coverage

The checks verify checkouts and run nothing from them, so their coverage
of every pinned repository is checkout provenance: evidence that
integration has the reviewed source, never that the source builds or
works. Runtime coverage comes only from a runtime check that the owner of
the repository supports. `scripts/opentlv_workspace/coverage.py` records
the runtime contract of each managed repository:

| Repository | Runtime contract | Coverage |
| --- | --- | --- |
| `github.com/OpenTLV/.github` | None | Checkout provenance only, in every run. |
| `github.com/OpenTLV/opentlv` | The [Core smoke](#core-smoke) | Checkout provenance, and runtime coverage only from a Core smoke whose outcome in the same run is `passed`. |
| `github.com/OpenTLV/opentlv-corpus` | None | Checkout provenance only. |
| `github.com/OpenTLV/opentlv-probe` | None | Checkout provenance only. |
| `github.com/OpenTLV/opentlv-testlab` | None | Checkout provenance only. |

Both scenarios apply every [checkout verification](#checkout-verification)
check to each repository. Each report records the origin identity, revision,
and check outcomes. A failed check fails its scenario and Full integration.
Verification uses read-only Git commands with hooks and file system monitors
disabled. The Core smoke selects only Core. The community repository, Corpus,
Probe, and TestLab contribute checkout evidence on every platform.

Each pinned repository gets one coverage class:

| Coverage | Meaning |
| --- | --- |
| `runtime` | Both scenarios verified the checkout, the runtime contract is the Core smoke, and the smoke passed. |
| `checkout-only` | Both scenarios verified the checkout, and nothing from it ran or the runtime check did not pass. |
| `incomplete` | A scenario did not verify the checkout, so the run gives the repository no coverage. A passed smoke never makes up for it. |

A scenario counts as verifying a checkout only if its evidence was
accepted and its report entry for the repository is `"verified"`, with
every check passed and the pinned repository and revision found.

After the outcome of each run, the script prints the coverage of each
pinned repository, in inventory order. For a passing run without the
smoke:

```text
Coverage: checkout provenance only; nothing from a checkout was run
  .github (github.com/OpenTLV/.github): checkout-only: verified in sibling and remote; no runtime contract, so nothing from it is ever run
  opentlv (github.com/OpenTLV/opentlv): checkout-only: verified in sibling and remote; no runtime coverage, because the Core smoke was not requested
  opentlv-corpus (github.com/OpenTLV/opentlv-corpus): checkout-only: verified in sibling and remote; no runtime contract, so nothing from it is ever run
  opentlv-probe (github.com/OpenTLV/opentlv-probe): checkout-only: verified in sibling and remote; no runtime contract, so nothing from it is ever run
  opentlv-testlab (github.com/OpenTLV/opentlv-testlab): checkout-only: verified in sibling and remote; no runtime contract, so nothing from it is ever run
```

With `--core-smoke remote` and a passed smoke, Core is shown as
`runtime: verified in sibling and remote; the Core smoke passed`. A smoke
that failed, was unavailable, or left rejected evidence is named as the
reason for no runtime coverage. A checkout that one scenario did not verify
is shown, for example, as `incomplete: verified in remote only, not in
sibling`. If the pins cannot be resolved, the coverage is reported as
unknown.

The coverage fails closed. A pinned repository without a runtime contract
in `scripts/opentlv_workspace/coverage.py` fails the run, because whether
it has runtime coverage cannot be stated; classifying a repository is part
of [changing the inventory](inventory.md#changing-the-inventory). Full
integration passes only if every pinned repository has a known contract
and a checkout that both scenarios verified.

The provenance and smoke reports are unchanged: they record their own
evidence, whatever the contract. The coverage of each repository is
recorded in the [aggregated report](#aggregated-report).

### Aggregated report

Full integration writes `full-integration.json` into its output directory
after every run, also when the run fails. Only a usage error, or an
aggregated report of an earlier run that cannot be removed, stops it before
anything runs. It combines the evidence of the run in one JSON object,
encoded in UTF-8 with LF line endings, with the keys in this order:

| Key | Value |
| --- | --- |
| `schema` | Always `"opentlv-full-integration"`. |
| `schema_version` | The report format version. The current version is `1`. |
| `status` | `"passed"` if the run passed, as the [exit status](#full-integration-result) `0` describes, otherwise `"failed"`. |
| `workspace` | An object with `revision`, the [workspace revision](#workspace-revision) that every accepted report records. `null` if no accepted report records one, or if they disagree. |
| `options` | An object with `transport`, `"https"` or `"ssh"`, and `core_smoke`, the scenario of the smoke or `null` if it was not requested. |
| `platform` | An object with `system` and `machine`, the operating system and processor architecture as Python reports them, such as `Windows` and `AMD64`, or `null` if unknown, and `python`, the Python version that ran full integration, such as `3.13.1`. |
| `runs` | One [run entry](#run-entries) each for `sibling`, `remote`, and `core-smoke`, in this order. |
| `repositories` | One [repository entry](#aggregated-repository-entries) per pin, in inventory order. Empty if the pins cannot be resolved. |
| `durations_ms` | How long each run took, in whole milliseconds: `sibling`, `remote`, and `core-smoke`, each `null` if the run did not start, and `total`, the whole run including reading the pins. |
| `problems` | Every problem, as [problem entries](#aggregated-problems). |

The workspace revision, the options, and the platform form the execution
identity of the run. The workspace revision and the pins identify what was
checked; the options and the platform how and where.

#### Run entries

| Key | Value |
| --- | --- |
| `name` | `"sibling"`, `"remote"`, or `"core-smoke"`. |
| `scope` | What the run checks: `"checkout-provenance"` for a scenario, the checkouts of every pinned repository, and `"core-runtime"` for the smoke, the build, installation, and examples of Core. |
| `scenario` | The checkout scenario of the run, or `null` for a smoke that was not requested. |
| `outcome` | The [scenario outcome](#scenario-outcomes) or the [Core smoke outcome](#core-smoke-outcome). |
| `exit_status` | The exit status of the run, or `null` if it did not start. |
| `report` | The report that the run wrote, relative to the output directory: `sibling.json`, `remote.json`, or `core-smoke/report.json`. `null` if the run did not start or wrote no report, so the report of an earlier run is never named. The value records what full integration found when it read the report; the files are not checked again when the aggregated report is written. The logs of the smoke are in `core-smoke/logs/`, as its report lists them. |

#### Aggregated repository entries

| Key | Value |
| --- | --- |
| `directory` | The inventory `directory`. |
| `repository` | The repository identity of the pin. |
| `revision` | The pinned revision. |
| `actual` | An object with `sibling`, `remote`, and `core-smoke`: the revision at `HEAD` that the accepted report of each run recorded for the checkout, or `null` if the run did not check it, its evidence was rejected, or the revision was not read. The smoke checks only Core. |
| `verified_in` | The scenarios that verified the checkout, in scenario order. |
| `contract` | The runtime contract, `"none"` or `"core-smoke"`, or `null` if the repository is not classified, which fails the run. |
| `coverage` | The [coverage class](#coverage): `"runtime"`, `"checkout-only"`, or `"incomplete"`. |

#### Aggregated problems

| Key | Value |
| --- | --- |
| `run` | The run that the problem belongs to, or `null` for a problem across the runs, such as a difference between the reports, pins that cannot be resolved, or an unclassified repository. |
| `source` | The `source` of the problem in the accepted report of the run, or `"full integration"` for a problem that full integration found itself. |
| `location` | The `location` of the problem in the accepted report; for rejected evidence, the path of the report relative to the output directory; otherwise `null`. |
| `message` | What is wrong. |

The problems appear in the order of the runs, then the problems across
the runs. An accepted report contributes its own problems. A rejected
report contributes only why it was rejected: nothing else from it is
trusted, so it contributes no revision either.

The report fails closed. It says `"passed"` only when the run exits with
status `0`, and then it lists no problem. A report that says `"failed"`
lists at least one problem. A consumer must treat a run as successful only
if `status` is `"passed"`, and as giving runtime coverage of a repository
only if its `coverage` is `"runtime"`.

Everything except `durations_ms` is deterministic: two runs of the same
workspace revision with the same checkouts, options, platform, and Python
version write the same values. To compare two runs, ignore
`durations_ms`.

The report follows the [sensitive data](#sensitive-data) rules of a
provenance report. Paths of reports are relative to the output directory.
Every message and location, also those copied from another report, is
redacted again, with the host checkout as `<workspace>`, the system
temporary directory as `<temporary>`, the home directory as `~`, and the
output directory as `<output>`.

`schema_version` changes under the same rules as the
[provenance report version](#report-versioning).

A run with an unavailable Core smoke, shortened to the Core entry:

```json
{
  "schema": "opentlv-full-integration",
  "schema_version": 1,
  "status": "failed",
  "workspace": {
    "revision": "0fe5c4f67251828fd137f90cf639b7b2b795eac5"
  },
  "options": {
    "transport": "https",
    "core_smoke": "remote"
  },
  "platform": {
    "system": "Linux",
    "machine": "x86_64",
    "python": "3.13.1"
  },
  "runs": [
    {
      "name": "sibling",
      "scope": "checkout-provenance",
      "scenario": "sibling",
      "outcome": "passed",
      "exit_status": 0,
      "report": "sibling.json"
    },
    {
      "name": "remote",
      "scope": "checkout-provenance",
      "scenario": "remote",
      "outcome": "passed",
      "exit_status": 0,
      "report": "remote.json"
    },
    {
      "name": "core-smoke",
      "scope": "core-runtime",
      "scenario": "remote",
      "outcome": "unavailable",
      "exit_status": 3,
      "report": "core-smoke/report.json"
    }
  ],
  "repositories": [
    {
      "directory": "opentlv",
      "repository": "github.com/OpenTLV/opentlv",
      "revision": "e5e559376b1063980c60f03342d9ed1d21a201b9",
      "actual": {
        "sibling": "e5e559376b1063980c60f03342d9ed1d21a201b9",
        "remote": "e5e559376b1063980c60f03342d9ed1d21a201b9",
        "core-smoke": "e5e559376b1063980c60f03342d9ed1d21a201b9"
      },
      "verified_in": [
        "sibling",
        "remote"
      ],
      "contract": "core-smoke",
      "coverage": "checkout-only"
    }
  ],
  "durations_ms": {
    "sibling": 412,
    "remote": 2871,
    "core-smoke": 655,
    "total": 3964
  },
  "problems": [
    {
      "run": "core-smoke",
      "source": "cmake",
      "location": null,
      "message": "cmake not found in the absolute PATH directories; install CMake 3.15 or newer with a C99 and a C++17 compiler and add it to PATH, or pass its location with --cmake"
    }
  ]
}
```

### Pinned sibling checkouts

The sibling scenario only verifies existing checkouts. A fresh host
checkout, such as the one of the hosted workflow, has none.
`scripts/checkout_pinned_siblings.py` creates them at the pinned commits:

```sh
python scripts/checkout_pinned_siblings.py
python scripts/checkout_pinned_siblings.py --transport ssh
```

| Option | Meaning |
| --- | --- |
| `--transport https` or `--transport ssh` | The transport of the remote URLs. The default is HTTPS. |
| `--git PATH` | The Git executable. The default is found on the absolute `PATH` directories. |
| `--root PATH` | The host checkout. The default is the checkout of the script. |

It resolves the manifest like the [check](#running-a-check) and creates
one checkout per pin at `<parent of the host checkout>/<inventory directory>`,
where [bootstrap](bootstrap.md) would place it. Each checkout is made with
the commands, isolation settings, and time limits of the
[remote scenario](#remote-scenario): only the pinned commit is fetched and
checked out detached, `origin` is the canonical URL of the chosen
transport, and the result must pass
[checkout verification](#checkout-verification).

Existing checkouts are never changed. Every sibling path must be new: if
anything exists at one of them, every such path is reported and no Git
command runs. To use contributor checkouts, bring them to the pinned
commits yourself instead. A failure does not stop the repositories that
follow it, and nothing is removed afterwards: whatever a failed checkout
left stays for inspection and must be moved aside before the script runs
again.

| Exit status | Meaning |
| --- | --- |
| `0` | Every pinned commit was checked out and verified. |
| `1` | The plan cannot be resolved, a sibling path already exists, or a checkout failed. |
| `2` | Usage error. Nothing is checked out. |

The new checkouts keep the isolation settings of the remote scenario in
their local Git configuration, so no hook runs in them. In the sibling
scenario, full integration verifies them like any other sibling checkout.

### Reproducing full integration

A run is identified by the workspace revision and the pins that its
[aggregated report](#aggregated-report) records. To reproduce a run of the
hosted workflow, or a supported run on your own machine, start from an
empty directory, so that the sibling checkouts are created at the pins:

```sh
mkdir opentlv-full
cd opentlv-full
git clone https://github.com/OpenTLV/opentlv-workspace.git
cd opentlv-workspace
git switch --detach <workspace revision>
python scripts/check_inventory.py
python scripts/checkout_pinned_siblings.py
python scripts/run_full_integration.py --core-smoke remote
```

The hosted workflow runs the last three commands in a checkout of the
workspace revision. Leave out `git switch` to check the current `main`,
and leave out `--core-smoke remote` for checkout provenance only. The Core
smoke needs the [prerequisites](#prerequisites) of the smoke; pass `--cmake` if CMake is
not on `PATH`. The reports are written to `build/integration/full` in the
host checkout. A local run is not a CI result: report it as local
validation, with the platform and toolchain that its reports record.

To run full integration in CI, start the
[Full integration workflow](ci.md#full-integration) on the
**Actions** tab, or with the GitHub CLI:

```sh
gh workflow run full-integration.yml --ref main -f core-smoke=remote
```

The workflow checks the workspace revision of the chosen ref and the pins
of its `integration.toml`. To check other pins, change them in a pull
request, as [reviewing and changing pins](#reviewing-and-changing-pins)
describes, and run the workflow on its branch before the merge.

### What full integration changes

Full integration writes only into its output directory: the report of each
scenario, the report and logs of a requested smoke under `core-smoke/`, and
the aggregated report, replacing those of an earlier run. The aggregated
report of an earlier run is removed before anything runs; if it cannot be
removed, nothing runs and the run fails, so an old aggregated report never
outlives a run. The checks change nothing else: the sibling scenario only
inspects the existing checkouts, and the remote scenario removes its
temporary directory before its check exits, also after a failure. The
smoke only reads the Core checkout and removes its temporary directories,
as [what the smoke changes](#what-the-smoke-changes) describes. Remotes are
only read. The reports are kept after a failure, and the
[sensitive data](#sensitive-data) rules of the check apply to them
unchanged. As with the check, the console output keeps absolute paths and
is meant for the person who runs the script.

## Core smoke

`scripts/run_core_smoke.py` is one small runtime check of the Core
repository, `github.com/OpenTLV/opentlv`, at its pinned commit. It builds
and installs the Core libraries from the verified checkout, builds the
Core examples against the installed package, and runs them. Checkout
verification shows that integration has the reviewed source; the smoke
shows that this source builds, installs, and works for a consumer.

The smoke is not a test suite. It never runs the unit, integration, ABI,
fuzz, or benchmark targets of Core, which Core runs in its own CI, and it
adds no test of its own beyond comparing the documented example output.
See [coverage](#coverage) for the checkout evidence each repository provides.

### Supported commands

The smoke runs only the commands that the Core README documents at the
pinned commit, in its *Build and install* and *Run the examples* sections.
The build directories and the installation prefix are in a new temporary
directory, `<smoke>`, and `<core>` is the verified Core checkout:

| Step | Command | Runs in | Time limit |
| --- | --- | --- | --- |
| `configure` | `cmake -S <core> -B <smoke>/build -DCMAKE_BUILD_TYPE=Release` | `<smoke>` | 600 seconds |
| `build` | `cmake --build <smoke>/build --config Release` | `<smoke>` | 1800 seconds |
| `install` | `cmake --install <smoke>/build --config Release --prefix <smoke>/install` | `<smoke>` | 300 seconds |
| `examples-configure` | `cmake -S <core>/examples -B <smoke>/build-examples -DCMAKE_BUILD_TYPE=Release -DCMAKE_PREFIX_PATH=<smoke>/install` | `<smoke>` | 600 seconds |
| `examples-build` | `cmake --build <smoke>/build-examples --config Release` | `<smoke>` | 1800 seconds |
| `examples-test` | `ctest -C Release -V` | `<smoke>/build-examples` | 300 seconds |
| `examples-output` | `ctest -C Release --show-only=json-v1`, then each listed test command | `<smoke>/build-examples` | 60 seconds for the listing and for each test |

The steps run in order and stop at the first failure; the steps after it
are not run. A step fails if its command cannot be started, exits with a
status other than `0`, or exceeds its time limit, and also if:

- `examples-configure` found the OpenTLV package anywhere but under
  `<smoke>/install`, as `OpenTLV_DIR` in its CMake cache records it. An
  OpenTLV package installed elsewhere on the system can therefore never
  satisfy the smoke.
- `examples-output` lists other tests than `opentlv-write`,
  `opentlv-read`, and `opentlv-write-cpp`, or one of them exits with a
  non-zero status or prints anything but its documented output:
  `12 34 00 03 AA BB CC` for both writers and `tag 12 34, value AA BB CC`
  for the reader. CTest checks only the exit status of the examples, so
  this step checks that they write and read the documented bytes.

Every step runs without `DESTDIR`, `OpenTLV_DIR`, and `OpenTLV_ROOT` in its
environment, in any letter case, and with MSBuild node reuse turned off, so
that no build process outlives its step. Other variables are passed on, so
`CMAKE_GENERATOR` chooses the generator and `CMAKE_BUILD_PARALLEL_LEVEL`
the parallelism, as for CMake itself. The libraries are static, the
default of the Core build.

The commands belong to the pinned Core commit. The
[pin review](#reviewing-and-changing-pins) checks that the Core README of a
new pin still documents them and the example output. If it does not, the
same pull request changes the smoke and this section, so the smoke never
runs a command that the pinned Core README does not document.

### Prerequisites

| Requirement | Documented by |
| --- | --- |
| CMake 3.15 or newer, with CTest from the same installation | Core README, *Build and install* |
| A C99 and a C++17 compiler that CMake finds | Core README, *Build and install* and *Run the examples* |
| Git, and for the remote scenario network access to the Core repository | [Checkout scenarios](#checkout-scenarios) |

The smoke uses the CMake given with `--cmake`, or else the first `cmake`
in the absolute `PATH` directories, and the `ctest` in the same directory.
If CMake is missing, does not run, or is older than 3.15, or CTest is not
next to it, the smoke is unavailable. A missing compiler makes the
`configure` or `examples-configure` step fail instead, because CMake
reports it with the same exit status as any other configuration error.

### Running the smoke

Run it from any directory with the scenario as its argument:

```sh
python scripts/run_core_smoke.py sibling
python scripts/run_core_smoke.py remote
python scripts/run_core_smoke.py remote --cmake "C:\Program Files\CMake\bin\cmake.exe"
```

| Option | Meaning |
| --- | --- |
| `sibling` or `remote` | The [checkout scenario](#checkout-scenarios) of the Core checkout. The remote scenario fetches only the pinned Core commit. |
| `--transport https` or `--transport ssh` | The transport of the remote URL in the remote scenario. The default is HTTPS. |
| `--cmake PATH` | The CMake executable. CTest must be in the same directory. The default is found on the absolute `PATH` directories. |
| `--git PATH` | The Git executable. The default is found on the absolute `PATH` directories. |
| `--root PATH` | The host checkout. The default is the checkout of the script. |
| `--output DIR` | Where to write `report.json` and the log of each step, `logs/<step>.log`. The default is `build/integration/core-smoke/<scenario>` in the host checkout, which Git ignores. The report and the logs of an earlier run are replaced. |

The smoke checks the [workspace revision](#workspace-revision) and selects
and [verifies](#checkout-verification) the Core checkout like the
[check](#running-a-check) does. A Core checkout that fails verification is
never built. After the steps, the checkout is verified again, and the
smoke fails if a step changed it. As in the check, a problem never stops
the parts that can still run: a workspace with uncommitted changes fails
the smoke, but the steps still run and record their evidence.

The script prints the Core checkout, CMake, the compilers that CMake
identified, the outcome of each step, and one `error:` line on standard
error for each problem. For a failed step it also prints the last 20 lines
of its log.

| Exit status | Status | Meaning |
| --- | --- | --- |
| `0` | `passed` | The workspace revision and the Core checkout were verified, every step passed, the checkout did not change, and the report was written. |
| `1` | `failed` | A check or a step failed, the plan could not be resolved, a temporary directory could not be created or removed, or the report could not be written. |
| `2` | | Usage error. Nothing runs and no report is written. |
| `3` | `unavailable` | Every check passed, but CMake is missing or cannot be used, so no step ran. |

Unavailable is never success: the run has verified checkouts but no
runtime coverage, and a consumer must report it as such, never as a
passed smoke. If a check also failed, the smoke fails instead.

### Smoke report

The report is a JSON object encoded in UTF-8 with LF line endings, written
also when the smoke fails or is unavailable. Keys appear in this order:

| Key | Value |
| --- | --- |
| `schema` | Always `"opentlv-core-smoke"`. |
| `schema_version` | The report format version. The current version is `1`. |
| `status` | `"passed"`, `"failed"`, or `"unavailable"`, as in the exit status table. |
| `scenario` | `"sibling"` or `"remote"`. |
| `workspace` | The [workspace evidence](#workspace-evidence), as in a provenance report. |
| `repository` | The [repository entry](#repository-entries) of the Core repository, as in a provenance report, from the verification before the steps. `null` if the inventory or the manifest is invalid, Git is not found, or the manifest pins no Core repository. |
| `toolchain` | The platform and the tools, described below. |
| `steps` | One entry per step, in the order of the [supported commands](#supported-commands). |
| `source_unchanged` | `true` if the Core checkout passed verification again after the steps, `false` if it did not, and `null` if no step ran. |
| `problems` | Every problem, in the order it was found, as in a provenance report. Besides the sources of a provenance report, `source` is `cmake` for a missing or unusable CMake, which makes the smoke unavailable, and `core smoke` for a failed step, with the step as `location`. |

`toolchain` has the keys `system` and `machine`, the operating system and
processor architecture as Python reports them, such as `Windows` and
`AMD64`; `cmake`, the version that `cmake --version` printed, such as
`3.31.6` or `4.3.1-msvc1`; and `c_compiler` and `cxx_compiler`, the
compilers that CMake identified when it configured the examples, such as
`GNU 13.3.0` or `MSVC 19.52.37029.0`. A value that was not observed is
`null`.

Each step has these keys:

| Key | Value |
| --- | --- |
| `name` | The step, such as `configure`. |
| `outcome` | `"passed"`, `"failed"`, or `"not-run"`. The steps stop at the first failure, so every step after it is `"not-run"`. |
| `exit_status` | The exit status of the command, or `null` if the step did not run, could not be started, or exceeded its time limit. |
| `command` | The command as a list of arguments, starting with `cmake` or `ctest`, or `null` if the step did not run. |
| `log` | `logs/<step>.log`, relative to the output directory, or `null` if the step did not run. |
| `problem` | Why the step failed, or `null`. Each problem is also listed under `problems`. |

A report records runtime coverage only if its `status` is `"passed"`. It
says `"passed"` only if the workspace and the Core checkout are verified,
every step passed, `source_unchanged` is `true`, and no problem is listed.
It says `"unavailable"` only if the workspace and the Core checkout are
verified, no step ran, and the only problem is the unusable CMake.

The report follows the [sensitive data](#sensitive-data) rules of a
provenance report, and the temporary directory of the smoke is replaced
with `<smoke>`. A run with the same workspace revision, checkouts, and
toolchain writes the same bytes, but `toolchain` differs between machines
by design: it records the configuration that the smoke ran on.

The logs follow the same replacement rules, also for paths written with
`/` on Windows, as CMake writes them. They repeat the output of CMake, the
compiler, and the examples, which can contain other absolute paths, such
as the location of the compiler. The console output keeps absolute paths.

`schema_version` changes under the same rules as the
[provenance report version](#report-versioning).

### What the smoke changes

The smoke writes only the report and the logs into its output directory,
and removes the logs of an earlier run first. Everything that CMake
writes, including the installation, is in a temporary directory named
`opentlv-core-smoke-<random suffix>` in the system temporary directory,
which is removed when the steps are done, also after a failure. The remote
scenario removes its checkout in the same way. If a temporary directory
cannot be removed, the smoke fails and names it.

The Core checkout is only read. Every build is out of source, so CMake
writes nothing into the checkout, and the verification after the steps
proves it. Nothing is installed outside the temporary directory.

### Platforms and validation

The Core README at the pinned commit requires CMake 3.15 and C99 and C++17
compilers. The compiler and architecture matrix of Core lists the
configurations that Core's own CI builds: GCC 13 and Clang 18 on Ubuntu
24.04 x64, and MSVC v143 on Windows Server 2022 for x86 and x64. Other
configurations are optional builds of Core. The smoke does not decide
whether a toolchain is in that matrix. It records the toolchain in its
report, so a statement about a platform can be limited to the
configurations that a report shows.

| Date | Platform | Toolchain | Run | Result |
| --- | --- | --- | --- | --- |
| 2026-12-07 | Windows 10 22H2 (10.0.19045), x86-64 | CMake 4.3.1-msvc1 of Visual Studio Community 2026 with its default generator, MSVC 19.52.37029.0 for C and C++ | Remote scenario, Core at `e5e559376b1063980c60f03342d9ed1d21a201b9` | All seven steps passed in 18 seconds, and the Core checkout was unchanged. With `CMAKE_GENERATOR` set to a generator that does not exist, `configure` failed with exit status 1 and no later step ran. |
| 2026-12-08 | Windows 10 22H2 (10.0.19045), x86-64 | The same toolchain | Full integration with `--core-smoke remote`, run by the scripts of [#75] against a fresh clone of workspace revision `abed692` whose siblings `scripts/checkout_pinned_siblings.py` created over HTTPS | Both scenarios and all seven steps passed in 17 seconds, and Core had `runtime` coverage. An untracked file in the Core sibling then failed the sibling scenario and the run with exit status 1, and a second run of `scripts/checkout_pinned_siblings.py` refused the existing siblings and changed nothing. |

This configuration meets the requirements of the Core README but is not
in Core's CI matrix. The [Full integration workflow](ci.md#full-integration)
runs the smoke on two configurations of that matrix: GCC 13 on
`ubuntu-24.04` x86-64 and MSVC v143 for x64 on `windows-2022`. These hosted
runs passed, from workspace revision `865230a` with Core at
`e5e559376b1063980c60f03342d9ed1d21a201b9`:

| Date | Run | Platform | Toolchain | Result |
| --- | --- | --- | --- | --- |
| 2026-12-08 | [Full integration #1], `core-smoke=remote` | `ubuntu-24.04`, x86-64 | GCC 13.3.0 for C and C++, with the CMake and default generator of the image | Both scenarios and all seven smoke steps passed, and Core had `runtime` coverage. The Full integration step took about 4 seconds. |
| 2026-12-08 | [Full integration #1], `core-smoke=remote` | `windows-2022`, x86-64 | MSVC 19.44.35230.0 (v143) for C and C++, with the CMake of the image and its default Visual Studio 2022 generator | Both scenarios and all seven smoke steps passed, and Core had `runtime` coverage. The Full integration step took about 24 seconds. |
| 2026-12-08 | [Full integration #2], `core-smoke=sibling` | `ubuntu-24.04`, x86-64 | The same toolchain as in run #1 | Both scenarios and all seven smoke steps passed, and Core had `runtime` coverage. The Full integration step took about 18 seconds. |
| 2026-12-08 | [Full integration #2], `core-smoke=sibling` | `windows-2022`, x86-64 | The same toolchain as in run #1 | Both scenarios and all seven smoke steps passed, and Core had `runtime` coverage. The Full integration step took about 24 seconds. |

In both runs, `macos-15` arm64 passed both scenarios with checkout
provenance only, as the workflow runs no smoke there, and the aggregate
`full-integration` check passed. The durations are those of the workflow
step; the aggregated report of each platform, in the artifacts of the run,
records them in milliseconds. Record a new row only for a run that passed,
with the toolchain that its smoke report records. Clang 18, x86, and
shared libraries, which Core's CI also builds, have no recorded smoke.

## Release snapshot

`scripts/release_snapshot.py` binds a Workspace release candidate to the
evidence that it was integrated. Its snapshot is a small JSON file that
names the candidate commit, the reviewed pins of that commit's
`integration.toml`, and the passed
[aggregated reports](#aggregated-report) of Full integration of that
commit. Anyone who has the candidate commit and the same reports can check
the snapshot again with `verify`. The snapshot publishes nothing, changes
no pin, and leaves the provenance and aggregated report formats unchanged;
the release workflow consumes it.

The snapshot reuses the existing checks and repeats none of them. The
candidate checkout is checked like the host checkout of a
[provenance report](#workspace-revision), and the pins are read with the
validation that [full integration](#scenario-outcomes) uses. Only the
aggregated report, which no other script reads, is judged here.

### Generating and verifying a snapshot

Run it from any directory, with one `--evidence` option for each
aggregated report, for example one per platform of the
[Full integration workflow](ci.md#full-integration):

```sh
python scripts/release_snapshot.py generate --revision <candidate SHA> --evidence linux/full-integration.json --evidence windows/full-integration.json --evidence macos/full-integration.json
python scripts/release_snapshot.py verify build/release/snapshot.json --revision <candidate SHA> --evidence linux/full-integration.json --evidence windows/full-integration.json --evidence macos/full-integration.json
```

| Option | Meaning |
| --- | --- |
| `generate` | Check the candidate and its evidence, and write the snapshot. |
| `verify SNAPSHOT` | Check that `SNAPSHOT` is exactly the snapshot that `generate` writes for the candidate and the same evidence. |
| `--evidence PATH` | An aggregated report, `full-integration.json`. Required at least once; repeat it for each report. The order does not matter. |
| `--revision SHA` | The full 40-digit commit SHA that the candidate checkout must be at. Optional; without it, the commit at `HEAD` is the candidate. |
| `--output PATH` | Only with `generate`: where to write the snapshot. The default is `build/release/snapshot.json` in the candidate checkout, which Git ignores. It must be outside the candidate checkout or at a path in it that Git ignores, and it must not be an `--evidence` file. An existing file is replaced. |
| `--git PATH` | The Git executable. The default is found on the absolute `PATH` directories. |
| `--root PATH` | The candidate checkout. The default is the checkout of the script. |

`generate` collects every problem, prints one `error:` line on standard
error for each, and writes the snapshot only if it finds none:

1. The candidate checkout must be the root of a Git work tree with a
   commit, no hidden changes, and a clean work tree, as for the
   [workspace revision](#workspace-revision), and at `--revision` if it is
   given. The output must not change it or the evidence, as
   [what generating a snapshot changes](#what-generating-a-snapshot-changes)
   describes.
2. The inventory and the manifest of the candidate must be valid, as
   [validation](#validation) describes.
3. At least one report must be given. Each one is read once, and the
   SHA-256 digest of exactly the bytes that were read identifies it. A
   report is accepted only if it is a JSON object without a repeated key
   or a NaN or infinite number, and it is an aggregated report of version
   `1` with the documented keys in their order that:
   - says `"passed"` and lists no problem;
   - records the candidate commit as the workspace revision;
   - records a documented transport and a smoke scenario of `"sibling"`,
     `"remote"`, or `null`;
   - shows `sibling` and `remote` as passed with exit status `0` and their
     reports `sibling.json` and `remote.json`, and the `core-smoke` run as
     passed with `core-smoke/report.json` if the smoke was requested, and
     as `not-requested` without a report otherwise;
   - lists exactly the pins of the candidate, once each and in inventory
     order, each with the pinned revision as the actual revision of both
     scenarios, `verified_in` both scenarios, the
     [runtime contract](#coverage) of the repository, and `runtime`
     coverage with the pinned revision as the actual revision of the smoke
     only for Core with a requested smoke, `checkout-only` coverage and no
     smoke revision otherwise;
   - has a well-formed `platform` and `durations_ms`, whose values are not
     otherwise compared.
4. No two reports may have the same content, and no two may record the
   same `system` and `machine`, so that it is never ambiguous which run
   stands for a platform.

`verify` runs the same checks and then compares the snapshot with the one
that `generate` would write. Each difference is named by its path, such as
`repositories[1].revision` or `evidence[0].sha256`, and a snapshot with the
same values in another layout, key order, or line ending is rejected as
not canonical.

| Exit status | Meaning |
| --- | --- |
| `0` | `generate` wrote the snapshot, or `verify` verified it. |
| `1` | A check failed, or the snapshot cannot be read or written. `generate` writes nothing then and leaves an existing file at the output path unchanged. |
| `2` | Usage error, including a `--revision` that is not a full commit SHA. Nothing is checked or written. |

The console output names the candidate revision, the pins, and each
accepted report with its platform and digest, and keeps absolute paths.

### Snapshot format

The snapshot is a JSON object encoded in UTF-8 with LF line endings and
two-space indentation, with the keys in this order:

| Key | Value |
| --- | --- |
| `schema` | Always `"opentlv-workspace-release-snapshot"`. |
| `schema_version` | The snapshot format version. The current version is `1`. |
| `workspace` | An object with `repository`, always `"github.com/OpenTLV/opentlv-workspace"`, and `revision`, the full commit SHA of the candidate. |
| `repositories` | One object per pin of the candidate, in inventory order, with `directory`, the inventory `directory`, `repository`, the repository identity, and `revision`, the pinned commit. |
| `evidence` | One [evidence entry](#evidence-entries) per accepted report, ordered by platform `system` and `machine`, with `null` first, and then by digest. |

#### Evidence entries

| Key | Value |
| --- | --- |
| `sha256` | The SHA-256 digest of the bytes of the report, in lowercase hexadecimal. |
| `schema` | The `schema` of the report, `"opentlv-full-integration"`. |
| `schema_version` | The `schema_version` of the report, `1`. |
| `status` | The `status` of the report, always `"passed"`. |
| `platform` | The `platform` of the report. |
| `options` | The `options` of the report. |
| `runs` | The outcome of each run of the report, by name: `sibling`, `remote`, and `core-smoke`. |
| `coverage` | The coverage class of each pinned repository, by inventory directory, in inventory order. |

This example shows a candidate whose manifest pins two repositories.
The Linux and macOS report digests are illustrative.

```json
{
  "schema": "opentlv-workspace-release-snapshot",
  "schema_version": 1,
  "workspace": {
    "repository": "github.com/OpenTLV/opentlv-workspace",
    "revision": "884d5be534f7c8c9a3f312e369c65ff6a80f60e9"
  },
  "repositories": [
    {
      "directory": ".github",
      "repository": "github.com/OpenTLV/.github",
      "revision": "db813248c730dd29b217ad90d6a85a562ed98cd6"
    },
    {
      "directory": "opentlv",
      "repository": "github.com/OpenTLV/opentlv",
      "revision": "e5e559376b1063980c60f03342d9ed1d21a201b9"
    }
  ],
  "evidence": [
    {
      "sha256": "3f0c2a5be7c1d7d4b1e2f3a4b5c6d7e8f90112233445566778899aabbccddeef",
      "schema": "opentlv-full-integration",
      "schema_version": 1,
      "status": "passed",
      "platform": {
        "system": "Darwin",
        "machine": "arm64",
        "python": "3.11.9"
      },
      "options": {
        "transport": "https",
        "core_smoke": null
      },
      "runs": {
        "sibling": "passed",
        "remote": "passed",
        "core-smoke": "not-requested"
      },
      "coverage": {
        ".github": "checkout-only",
        "opentlv": "checkout-only"
      }
    },
    {
      "sha256": "9a8b7c6d5e4f30211203f4e5d6c7b8a9f0e1d2c3b4a5968778695a4b3c2d1e0f",
      "schema": "opentlv-full-integration",
      "schema_version": 1,
      "status": "passed",
      "platform": {
        "system": "Linux",
        "machine": "x86_64",
        "python": "3.11.9"
      },
      "options": {
        "transport": "https",
        "core_smoke": "remote"
      },
      "runs": {
        "sibling": "passed",
        "remote": "passed",
        "core-smoke": "passed"
      },
      "coverage": {
        ".github": "checkout-only",
        "opentlv": "runtime"
      }
    }
  ]
}
```

The snapshot contains no time stamp, duration, path, host name, or remote
URL. Problems are never copied into it, because a passed report lists
none.

### Reproducibility

The same candidate commit and the same report files give the same snapshot
bytes. The location and the name of the checkout and of the reports, the
order of the `--evidence` options, and the platform and Python version
that run `generate` do not change them.

What may legitimately vary between snapshots of one candidate is only the
evidence that they bind:

- A new Full integration run of the same candidate writes new reports with
  other durations, so their `sha256` differs even when everything else is
  the same.
- A run on another runner image or Python version records another
  `platform`, and a run with other workflow inputs other `options`, `runs`,
  and `coverage`.
- The set of entries depends on which reports are given.

`workspace` and `repositories` never vary for one candidate commit. To
compare the evidence of two runs, compare everything except
`evidence[].sha256`.

### What a snapshot establishes

A verified snapshot shows that the candidate checkout is at the recorded
commit, that its pins are the recorded ones, and that each given report
says Full integration passed for exactly that commit and those pins. The
digest binds the snapshot to the exact report files.

It does not show where a report came from. That the reports are the
artifacts of a hosted Full integration run of the candidate commit is
established by the [release gate](ci.md#release-gate), which writes one
snapshot for each of its two Full integration runs, and that each pinned
commit exists and was reviewed is established by the
[pin review](#reviewing-and-changing-pins).

### What generating a snapshot changes

`generate` and `verify` only read the candidate checkout and the reports;
they change no checkout and run nothing from a managed repository.
`generate` writes only the snapshot, to a new file next to the output path
that then replaces it, so the path never holds a partial snapshot.

The output must therefore be outside the candidate checkout, or at a path
in it that Git ignores, such as the default under `build/`. `generate`
asks Git with `git check-ignore` after resolving links and `..`, and
refuses any other path in the checkout: a tracked file such as
`integration.toml`, also one in an ignored directory, a new file that Git
would see as untracked, the Git directory, and the checkout itself. It
also refuses an output that is one of the `--evidence` files. In each case
it writes nothing and exits with status `1`.

### Snapshot versioning

`schema_version` identifies the keys and values in this section, under the
same rules as the [provenance report version](#report-versioning). A
consumer rejects a version that it does not support. Each evidence entry
records the `schema` and `schema_version` of its report, and `generate`
accepts only version `1` of the aggregated report; accepting another
version of it is a change of the rules in this section.

## Platform limitations

Pinned integration uses only Git and the Python standard library and runs
on Windows, Linux, and macOS. The [test matrix](ci.md#test-matrix) verifies
it there with fixture repositories, within the
[limits of the offline tests](testing.md#limits-of-the-offline-tests).
The [Core smoke](#core-smoke) also needs CMake and compilers, and has been
run only on the configurations in its
[validation record](#platforms-and-validation). These limitations apply:

| Area | Limitation |
| --- | --- |
| Object format | Only SHA-1 repositories are supported. A SHA-256 commit name cannot be pinned. |
| Remote scenario | Needs network access to the host of each repository, and the server must allow fetching a commit by its SHA, as GitHub does for commits reachable from a branch. Git never prompts for credentials. |
| Long paths on Windows | Git for Windows refuses paths longer than 260 characters unless `core.longpaths` is enabled. The remote scenario checks out under the system temporary directory, which lengthens every path; set `TMPDIR` to a shorter directory if a checkout fails for this reason. |
| Open files on Windows | The temporary directory cannot be removed while another process, such as an antivirus scanner or a search indexer, holds a file in it. The run fails and names the directory, which can then be removed by hand. |
| Links | A sibling checkout that is a symbolic link or, on Windows, a directory junction is reported as an alias and never used. |
| Case-insensitive file systems | On the default file systems of Windows and macOS, a sibling checkout whose name differs from the inventory only in case is reported as a conflict and never used. |
| Report paths | Locations keep the path separator of the platform, `\` on Windows. Reports of the same run on Windows and on Linux or macOS therefore differ; compare reports from the same platform. |
| Core smoke toolchain | Without CMake 3.15 or newer and CTest, the smoke is unavailable and gives no runtime coverage. Without a C99 or C++17 compiler, it fails. It builds static Release libraries with the default or `CMAKE_GENERATOR` generator only; shared libraries, other configurations, and cross builds are not covered. |
| Core smoke on Windows | The Visual Studio generators build under the system temporary directory, which lengthens every path; set `TMPDIR` to a shorter directory if a build fails for this reason. |

## Ordering

Pins follow the [inventory order](inventory.md#ordering). Within an entry,
write the keys in the order `host`, `owner`, `name`, `revision`. Comments
are allowed and ignored.

## Versioning

`version` identifies the set of keys and rules in this document. Adding,
removing, or renaming a key, or changing a rule so that a valid manifest
becomes invalid or changes meaning, requires a new version. A tool rejects
a version it does not support.

## Reviewing and changing pins

A pin records a maintainer decision that a commit is fit for integration.
Never write a revision that was not reviewed, such as one copied from a
local branch, a fork, an unmerged pull request, or an example.

To change one or more pins:

1. Propose the change in an issue that names the repositories and the
   reason, for example a release, a fix that integration needs, or a
   regular update.
2. Choose a commit on the default branch of the managed repository that
   has passed that repository's required checks. Read its full SHA from
   the host, for example with
   `git ls-remote https://github.com/<owner>/<name>.git refs/heads/main`,
   or with `git rev-parse origin/main` after a fetch in a clean checkout.
3. In one pull request, replace the `revision` of each changed entry and
   record the change in the [changelog](../CHANGELOG.md).
4. In the pull request description, list for each changed pin the
   repository, the old and new SHA, where the new commit comes from, such
   as the merged pull request or release, and a compare link of the form
   `https://github.com/<owner>/<name>/compare/<old>...<new>`.
5. Run the [validation](#validation) and the remaining
   [local checks](development.md#run-the-local-checks).

The reviewer confirms that:

- Each new SHA in the manifest matches the SHA in the description,
  character for character.
- Each commit belongs to the named repository and is reachable from its
  default branch, for example with
  `git merge-base --is-ancestor <new> origin/main` after a fetch.
- The required checks of each commit passed in the managed repository.
- The changes between the old and new pin are understood, in particular
  changes to build, test, or interface behavior that integration depends
  on.
- For a new Core pin, the *Build and install* and *Run the examples*
  sections of the Core README at the new commit still document the
  [supported commands](#supported-commands) and the example output of the
  Core smoke. Otherwise the same pull request changes the smoke to the
  newly documented commands, and the pin is reviewed together with that
  change.

The pull request review is the pin review. Its approval and the merge
commit record who reviewed which revisions. A pin is never changed in a
pull request that has another purpose, except when the inventory changes
and the added repository needs its first pin.

## Validation

`scripts/check_inventory.py` validates the manifest together with the
inventory and the editor workspace:

```sh
python scripts/check_inventory.py
```

It reports every rule violation in this document, including missing,
extra, duplicate, non-canonical, and out-of-order pins, with one line for
each problem that names the file, the entry, and the rule. While the
inventory is invalid, it checks only the manifest's own rules and reports
that the pins were not compared with the inventory. The exit status is `0`
if all files are valid, `1` if it finds a problem, and `2` for a usage
error. The `check-inventory` pre-commit hook and CI run it, as described in
[inventory validation](inventory.md#validation).

[#75]: https://github.com/OpenTLV/opentlv-workspace/issues/75
[Full integration #1]: https://github.com/OpenTLV/opentlv-workspace/actions/runs/48044184923
[Full integration #2]: https://github.com/OpenTLV/opentlv-workspace/actions/runs/48044264617
[TOML 1.0]: https://toml.io/en/v1.0.0
