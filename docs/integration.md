<!--
SPDX-FileCopyrightText: 2026 Marek Cingel
SPDX-License-Identifier: MIT
-->

# Integration manifest

[`integration.toml`](../integration.toml) at the repository root pins each
managed repository to a reviewed commit. Pinned integration builds and
tests exactly these commits, so two runs from the same workspace revision
use the same component sources. This document defines the file format, the
rules that validation enforces, how the workspace revision is recorded,
which checkouts integration uses, the provenance report that records them,
how full integration checks both scenarios, and how pins are reviewed and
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
[full integration](#full-integration). Building and testing the
components at the pinned revisions is not part of either; that belongs to
[#10].

### Sibling scenario

The sibling scenario uses the contributor's checkouts as they are. Each
path must pass [checkout verification](#checkout-verification), which
includes the read-only rules for
[existing checkouts](inventory.md#existing-checkouts). The scenario never
fetches, pulls, resets, checks out, cleans, or clones, so each checkout
keeps its branch, index, work tree, and uncommitted changes, also when
verification fails.

- A missing checkout is reported, never cloned. Create it with bootstrap,
  or use the remote scenario.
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
the existing check and repeats none of its checkout logic. Runtime smoke
tests of the components, an aggregated report, and a hosted workflow are
not part of it; they belong to [#10].

### Running full integration

Run it from any directory:

```sh
python scripts/run_full_integration.py
python scripts/run_full_integration.py --transport ssh
```

| Option | Meaning |
| --- | --- |
| `--transport https` or `--transport ssh` | The transport of the remote URLs in the remote scenario. The default is HTTPS. |
| `--output DIR` | Where to write the reports. The default is `build/integration/full` in the host checkout, which Git ignores. |
| `--git PATH` | The Git executable. The default is found on the absolute `PATH` directories. |
| `--root PATH` | The host checkout. The default is the checkout of the script. |

Each scenario runs in its own process, with the interpreter that runs the
script and this command:

```sh
python scripts/check_integration.py <scenario> --root <host checkout> --transport <transport> --report <output>/<scenario>.json
```

`--git` is passed on when it is given. The same command reproduces one
scenario on its own. The output of each check appears under a heading such
as `== Scenario 1 of 2: sibling ==`. A failed scenario never stops the
next one, and neither check reads the report of the other, so each
scenario keeps its own outcome and report.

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

Because each report is compared with the manifest, two reports that miss
the same repository cannot pass by agreeing with each other. The reports
that are not rejected must also record the same workspace revision and the
same pinned repositories and revisions. A difference fails the run as a
problem across the scenarios.

The script prints the outcome of each scenario with the exit status of its
check and the path of its report, and one `error:` line on standard error
for each rejected piece of evidence, each difference, and each problem
with the pins.

| Exit status | Meaning |
| --- | --- |
| `0` | Both scenarios passed, their evidence was accepted, and their reports agree. |
| `1` | A scenario failed, its evidence was rejected, the reports disagree, or the pins cannot be resolved. |
| `2` | Usage error. No scenario runs, and no report is written or removed. |

### What full integration changes

Full integration writes only the report of each scenario into its output
directory, replacing the reports of an earlier run. The checks change
nothing else: the sibling scenario only inspects the existing checkouts,
and the remote scenario removes its temporary directory before its check
exits, also after a failure. Remotes are only read. The reports are kept
after a failure, and the [sensitive data](#sensitive-data) rules of the
check apply to them unchanged. As with the check, the console output keeps
absolute paths and is meant for the person who runs the script.

## Platform limitations

Pinned integration uses only Git and the Python standard library and runs
on Windows, Linux, and macOS. The [test matrix](ci.md#test-matrix) verifies
it there with fixture repositories, within the
[limits of the offline tests](testing.md#limits-of-the-offline-tests).
These limitations apply:

| Area | Limitation |
| --- | --- |
| Object format | Only SHA-1 repositories are supported. A SHA-256 commit name cannot be pinned. |
| Remote scenario | Needs network access to the host of each repository, and the server must allow fetching a commit by its SHA, as GitHub does for commits reachable from a branch. Git never prompts for credentials. |
| Long paths on Windows | Git for Windows refuses paths longer than 260 characters unless `core.longpaths` is enabled. The remote scenario checks out under the system temporary directory, which lengthens every path; set `TMPDIR` to a shorter directory if a checkout fails for this reason. |
| Open files on Windows | The temporary directory cannot be removed while another process, such as an antivirus scanner or a search indexer, holds a file in it. The run fails and names the directory, which can then be removed by hand. |
| Links | A sibling checkout that is a symbolic link or, on Windows, a directory junction is reported as an alias and never used. |
| Case-insensitive file systems | On the default file systems of Windows and macOS, a sibling checkout whose name differs from the inventory only in case is reported as a conflict and never used. |
| Report paths | Locations keep the path separator of the platform, `\` on Windows. Reports of the same run on Windows and on Linux or macOS therefore differ; compare reports from the same platform. |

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

[#10]: https://github.com/OpenTLV/opentlv-workspace/issues/10
[TOML 1.0]: https://toml.io/en/v1.0.0
