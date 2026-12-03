<!--
SPDX-FileCopyrightText: 2026 Marek Cingel
SPDX-License-Identifier: MIT
-->

# Integration manifest

[`integration.toml`](../integration.toml) at the repository root pins each
managed repository to a reviewed commit. Pinned integration builds and
tests exactly these commits, so two runs from the same workspace revision
use the same component sources. This document defines the file format, the
rules that validation enforces, how the workspace revision is recorded, and
how pins are reviewed and changed.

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
[pin review](#reviewing-and-changing-pins) establishes that. The pinned
integration runner, which [#9] implements, will also verify the actual
revision of each checkout before using it.

## Workspace revision

The workspace revision is the commit of the host checkout that runs
integration. It identifies the integration run itself: the scripts, the
inventory, and the manifest that were used. It is recorded separately from
the pins, when integration runs, and never written into the manifest. A
commit cannot contain its own object name, and pinning an older workspace
commit would describe a different run.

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

[#9]: https://github.com/OpenTLV/opentlv-workspace/issues/9
[TOML 1.0]: https://toml.io/en/v1.0.0
