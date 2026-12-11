<!--
SPDX-FileCopyrightText: 2026 Marek Cingel
SPDX-License-Identifier: MIT
-->

# Managed repository inventory

[`repositories.toml`](../repositories.toml) at the repository root is the
single authoritative list of the repositories that the workspace manages.
Workspace tools and configuration read their repository list from it and
must not keep a separate one. This document defines the file format, the
meaning and rules of each field, and how to change the inventory.

## Host and managed repositories

The workspace checkout is the host. It is never an inventory entry and
never a clone target. Each managed repository is checked out next to the
host, in the directory that its entry names:

```text
<parent>/
├── <workspace checkout>/   the host, under any directory name
└── <directory>/            one per inventory entry
```

`<parent>` is the directory that contains the host checkout. Tools resolve
entries against it, never against the current working directory, so the
result is the same wherever a command is run from.

The inventory identifies repositories and their checkout directories only.
It does not record branches, revisions, remotes, or build settings. The
reviewed revisions that pinned integration uses are kept in the
[integration manifest](integration.md).

## File format

The inventory is a [TOML 1.0] document encoded in UTF-8. Python reads it
with the standard library `tomllib` module, so tools need no third-party
packages.

The top level has exactly these keys:

| Key | Type | Rules |
| --- | --- | --- |
| `version` | Integer | Inventory format version. The current version is `1`. |
| `repositories` | Array of tables | One table per managed repository. At least one entry. |

Each entry has exactly these keys, all non-empty strings:

| Key | Meaning | Rules |
| --- | --- | --- |
| `host` | Host name of the Git server | Lowercase DNS host name without a scheme, port, or user name, such as `github.com`. |
| `owner` | Account or organization that owns the repository | ASCII letters, digits, and hyphens. Must not start or end with a hyphen. |
| `name` | Repository name on the host | ASCII letters, digits, `.`, `_`, and `-`. Must not be `.` or `..`, and must not end with `.git`. |
| `directory` | Checkout directory under `<parent>` | See [checkout directory](#checkout-directory). |

Unknown keys, at the top level or in an entry, make the inventory invalid.
A tool rejects the whole file rather than ignoring a key it does not know.

## Repository identity

The `host`, `owner`, and `name` fields together identify a repository, for
example `github.com/OpenTLV/opentlv`. Write each value as the host displays
it. Identities are compared case-insensitively, because host names and
GitHub owner and repository names are case-insensitive. Two entries must not
have the same identity.

The identity does not depend on the transport. The inventory contains no
URLs, and tools derive the remote URL from the identity when they need one:

| Transport | Remote URL |
| --- | --- |
| HTTPS | `https://<host>/<owner>/<name>.git` |
| SSH | `git@<host>:<owner>/<name>.git` |

To check whether an existing checkout belongs to an entry, a tool reduces
its remote URL to an identity first. An HTTPS URL and an SSH URL for the
same repository, with or without the `.git` suffix, have the same identity.
The workspace scripts accept these remote forms:

| Form | Example |
| --- | --- |
| HTTPS URL | `https://github.com/OpenTLV/opentlv.git` |
| SSH URL | `ssh://git@github.com/OpenTLV/opentlv.git` |
| SCP-style SSH | `git@github.com:OpenTLV/opentlv.git` |

A remote reduces to an identity as follows:

- The host is converted to lowercase and must follow the `host` rule. A
  port is accepted only if it is the default port of the transport, `443`
  for HTTPS and `22` for SSH.
- The path must be exactly `<owner>/<name>`. One `.git` suffix, in any
  case, and one trailing `/` are removed. The owner and name must then
  follow the `owner` and `name` rules.
- The user name and any credentials do not change the identity. An SSH
  remote must not contain a password.
- Surrounding white space is ignored.

Any other remote is rejected, including local paths, `file://`, `http://`,
and `git://` URLs, other ports, extra path segments, a query, or a
fragment. Remote URLs can contain credentials, so error messages never
repeat the remote. A tool that shows a remote in a diagnostic shows it only
if the remote reduces to an identity, with user information other than the
SSH user `git` replaced by `***`. It replaces any other remote with
`<redacted remote>`.

No entry may identify the host repository,
`github.com/OpenTLV/opentlv-workspace`.

## Checkout directory

`directory` is the name of the managed checkout under `<parent>`. It is
usually the repository name, but it is stated explicitly, so tools never
derive it. The value must work as a directory name on Linux, macOS, and
Windows:

- It is a single path component. It contains no `/` or `\`, has no drive
  letter, and is not `.` or `..`.
- It uses only ASCII letters, digits, `.`, `_`, and `-`. It must not start
  with `-`, which Git and other tools could read as an option, and must not
  end with `.`, which Windows removes.
- It is not a Windows reserved device name, such as `CON`, `NUL`, `COM1`, or
  `LPT1`, with or without an extension.
- It is unique among entries when compared case-insensitively, because the
  default file systems on Windows and macOS are case-insensitive.
- It is not `opentlv-workspace`, the default directory name of the host
  checkout. Because the host can be cloned under any name, tools also reject
  an entry whose directory matches the actual host directory,
  case-insensitively.

## Existing checkouts

Before it changes anything, `scripts/bootstrap.py` classifies the path of
each entry, `<parent>/<directory>`, as one of these states:

| State | Meaning | Bootstrap |
| --- | --- | --- |
| Missing | Nothing exists at the path. | May clone the repository there. |
| Existing | The path is a checkout of the entry. | Leaves it unchanged. |
| Conflict | Anything else exists at the path. | Reports it and leaves it unchanged. |

A path is an existing checkout only if all of these hold:

- The directory name matches `directory` exactly, including case. On a
  case-insensitive file system, a directory whose name differs only in case
  is a conflict, because the editor workspace and other systems would not
  find it.
- The path is a real directory, not a file, a symbolic link, a Windows
  junction, or another alias that resolves elsewhere.
- The directory is the root of a Git work tree. A bare repository, a Git
  directory, a directory that is not in a Git repository, and a directory
  inside another checkout are conflicts. A linked work tree, whose `.git`
  is a file, is accepted.
- The repository has a remote named `origin`, and its URL reduces to the
  identity of the entry, as described in
  [repository identity](#repository-identity). The URL is read after Git
  applies `url.<base>.insteadOf` rewrites. The transport does not matter, so
  an SSH checkout is valid when bootstrap uses HTTPS.

Uncommitted changes, untracked files, the current branch, and the state of
other remotes do not affect the result. A dirty checkout of the right
repository is valid.

The inspection is read-only. It lists the parent directory and runs only
`git rev-parse`, `git remote`, and `git remote get-url origin`, with the
Git environment variables that select another repository, such as
`GIT_DIR` and `GIT_WORK_TREE`, removed. It never fetches, pulls, resets,
checks out, or otherwise changes an existing path, and it needs no network
access. A conflict message names the entry and the path, states the rule
that failed, and suggests a fix that does not delete data, such as moving
the path aside or adding the missing remote. It never repeats the error
output of Git, which can contain values from local configuration; a failed
Git command is reported by its name and exit status only.

## Cloning missing checkouts

Bootstrap clones a repository only into a path that inspection classified
as missing. Existing checkouts and conflicts are never cloned into, and the
clone of each missing path is independent, so one failure does not prevent
the others.

- Immediately before the clone, bootstrap checks again that nothing exists
  at the path. A path that appeared after inspection, including an empty
  directory, is reported and not cloned.
- The clone runs as `git clone --quiet --origin origin -- <url> <path>`,
  where `<url>` is the remote URL of the entry for the chosen
  [transport](#repository-identity) and `<path>` is the absolute path
  `<parent>/<directory>`. Git runs from an argument list, without a shell,
  and with the variables that select another repository removed. `--`
  keeps the URL and path from being read as options, and `--origin` names
  the remote `origin` regardless of `clone.defaultRemoteName`. Git itself
  refuses to clone into a path that is not an empty directory, so a path
  that appears while Git starts is not overwritten either.
- After a successful clone, bootstrap inspects the new checkout with the
  rules in [existing checkouts](#existing-checkouts). The clone succeeds
  only if it is the root of a Git work tree whose `origin` reduces to the
  identity of the entry, so a later run accepts it unchanged. A
  `url.<base>.insteadOf` rewrite to a remote that does not reduce to the
  identity fails this check.

Bootstrap never removes anything. When a clone fails, the message names the
entry, the path, and the exit status of `git clone`, and says whether Git
left data at the path. Git normally removes a directory that it created for
a failed clone, but it keeps the repository when, for example, the transfer
succeeds and the checkout of the files fails. Data that Git left, and a
clone that fails inspection, stay in place for the contributor to inspect
and move aside before running bootstrap again. As with inspection, the
output of Git is never repeated in a message.

A clone may contact the remote and can take a while. It has no time limit,
because Git can ask for credentials or a passphrase on the terminal.

## Bootstrap results

`scripts/bootstrap.py` runs in this order and stops at the first step that
finds a problem:

1. Read and validate the inventory and locate Git. If either fails, every
   problem is reported and no file is changed.
2. Inspect the path of every entry, as described in
   [existing checkouts](#existing-checkouts), before anything is cloned.
3. If any path is a conflict, clone nothing. Otherwise clone every missing
   path in [inventory order](#ordering), as described in
   [cloning missing checkouts](#cloning-missing-checkouts). A failed clone
   does not stop the clones that follow it.

Refusing every clone while a conflict exists keeps a run from preparing
only part of a workspace that the contributor must fix anyway. After the
conflict is resolved, the next run clones everything that is still missing.

Each entry gets exactly one outcome, reported in inventory order:

| Outcome | Status line | Meaning |
| --- | --- | --- |
| Cloned | `cloned` | The path was missing and now holds a verified checkout. |
| Skipped | `existing checkout, skipped` | The path was already a valid checkout and was not changed. |
| Conflict | `conflict, left unchanged` | The path holds something else and was not changed. |
| Failed | `clone failed` | The clone failed or did not pass verification. |
| Not cloned | `missing, not cloned` | The path is missing, but a conflict elsewhere blocked cloning. |

The last line of standard output counts each outcome. Standard error lists
one message for each conflict and failed clone, naming the entry, the path,
and a fix, followed by a line that says what to do next. Messages follow
the redaction rules of [repository identity](#repository-identity) and
never repeat the output of Git.

The exit status is `0` when every entry is cloned or skipped, `1` when the
inventory or Git is invalid, a path conflicts, or a clone fails, and `2`
for a usage error. Because valid checkouts are skipped, running bootstrap
again after fixing a problem is safe.

`--dry-run` stops after step 2. It reports each path as `missing`,
`existing checkout, left unchanged`, or `conflict`, changes no files, needs
no network access, and exits with `1` only if the inventory, Git, or a path
has a problem.

Bootstrap only prepares the checkouts. It does not build components,
install dependencies, or set up the contributor tools of a managed
repository. The [bootstrap guide](bootstrap.md) describes how to run it and
how to recover from each kind of problem.

## Ordering

Entries are sorted in ascending order by `host`, then `owner`, then `name`,
each compared after conversion to lowercase. Within an entry, write the keys
in the order `host`, `owner`, `name`, `directory`. The fixed order keeps
tool output deterministic and inventory changes easy to review. Tools that
report on repositories process them in inventory order.

## Versioning

`version` identifies the set of keys and rules in this document. Adding,
removing, or renaming a key, or changing a rule so that a valid inventory
becomes invalid or changes meaning, requires a new version. A tool rejects a
version it does not support instead of guessing.

## Editor workspace

[`opentlv.code-workspace`](../opentlv.code-workspace) at the repository root
is a multi-root VS Code workspace derived from the inventory. Sort the entire
`folders` array by its displayed `name` in ascending order, ignoring case.
The host participates under the fixed name `opentlv-workspace` with path `.`.
Each managed root uses its inventory `directory` as its name and
`../<directory>` as its path.

The current display order is `.github`, `opentlv`, `opentlv-corpus`,
`opentlv-probe`, `opentlv-testlab`, and `opentlv-workspace`.

VS Code resolves relative paths against the directory that contains the
workspace file, so the roots resolve wherever the host is checked out. The
file is plain JSON without comments, and `folders` is its only key. It
contains no settings, tasks, launch configurations, or extension
recommendations, so it never overrides a component's own build or editor
configuration and holds no machine-specific paths. Keep personal settings in
VS Code user settings.

A managed root whose checkout is missing appears in VS Code as a missing
folder. The other roots still open.

## Changing the inventory

Which repositories the workspace manages is a scope decision. Propose a
change in an issue before editing the inventory. In the pull request:

1. Add, change, or remove the entry in `repositories.toml`, keeping the
   [ordering](#ordering).
2. Update the `folders` array of `opentlv.code-workspace` and sort all roots
   by display name as described in [editor workspace](#editor-workspace).
3. Add, change, or remove the pin in `integration.toml` to match. An added
   repository needs a reviewed first revision, chosen and described as in
   [reviewing and changing pins](integration.md#reviewing-and-changing-pins).
4. Add, change, or remove the runtime contract of the repository in
   `scripts/opentlv_workspace/coverage.py`, as described in
   [coverage](integration.md#coverage). Full integration fails for a pinned
   repository without one.
5. Update every other consumer of the inventory in the same pull request,
   so no configuration lists a different set of repositories. Documentation
   links to the inventory instead of listing the repositories.
6. Record the change in the [changelog](../CHANGELOG.md).
7. Run the [validation](#validation), which checks the inventory rules and
   that the editor workspace roots and the manifest pins match the
   inventory, and fix every reported problem. Then run the remaining
   [local checks](development.md#run-the-local-checks).

After the change is merged, contributors clone an added repository next to
the host as described in
[set up the managed checkouts](development.md#set-up-the-managed-checkouts).
Removing an entry does not delete existing checkouts; contributors remove
them by hand if they no longer need them.

## Validation

`scripts/check_inventory.py` checks the inventory against every rule in
this document, checks that the editor workspace lists exactly the roots
that the inventory requires, and checks the
[integration manifest](integration.md#validation):

```sh
python scripts/check_inventory.py
```

The script uses only the Python standard library, reads only
`repositories.toml`, `opentlv.code-workspace`, and `integration.toml` in
the host checkout, and needs no network access and no managed checkouts.
It finds the host checkout from its own location, so it gives the same
result from any working directory, and it compares entries with the actual
host directory name. Pass `--root <path>` to check another host checkout.

The script prints one line for each problem, naming the file, the entry or
root, and the rule that failed, and reports every problem in one run. The
exit status is `0` if all three files are valid, `1` if it finds a problem,
and `2` for a usage error. While the inventory is invalid, the script checks
only the structure of the editor workspace and the manifest's own rules,
because the expected roots and pins are unknown.

The `check-inventory` pre-commit hook runs the script when the inventory,
the editor workspace, the manifest, or a workspace script changes. See
[contributor tooling](tooling.md#running-the-checks).

[TOML 1.0]: https://toml.io/en/v1.0.0
