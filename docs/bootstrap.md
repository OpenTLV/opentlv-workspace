<!--
SPDX-FileCopyrightText: 2026 Marek Cingel
SPDX-License-Identifier: MIT
-->

# Bootstrapping the workspace

`scripts/bootstrap.py` prepares a development workspace by cloning the
managed OpenTLV repositories next to the workspace checkout. This guide
covers how to run it, what it guarantees, and how to recover when it
reports a problem. The precise rules it follows are defined in the
[managed repository inventory](inventory.md); this guide links to them
rather than repeating them.

Bootstrap only places checkouts. It does not build components, install
dependencies, set up a managed repository's own contributor tools, or
update checkouts that already exist.

## Developer bootstrap and pinned integration

Bootstrap is for contributors setting up a place to work. A new clone gets
the current default branch of its repository, and an existing checkout is
accepted on whatever branch, revision, or uncommitted state it is in.
Bootstrap does not record or check revisions, so two workspaces prepared
with it can hold different code.

It is therefore not a way to reproduce a build or a test run. Reproducible
integration against reviewed, pinned revisions of the managed repositories
is a separate process that never changes developer checkouts: it either
inspects them read-only or checks out the pinned commits in a temporary
directory, as described in
[checkout scenarios](integration.md#checkout-scenarios). The revisions it
uses are recorded in the [integration manifest](integration.md). To run it
from a fresh clone, create the sibling checkouts at the pinned revisions
with [pinned sibling checkouts](integration.md#pinned-sibling-checkouts),
which only ever creates new checkouts, instead of with bootstrap.

## Prerequisites

- A clone of this repository, the host. Its parent directory must be
  writable, because the managed checkouts are created there.
- [Git](https://git-scm.com/), found on `PATH` or passed with `--git`.
- CPython 3.11 or later. Bootstrap uses only the standard library, so no
  virtual environment or contributor tools are needed. See
  [Python support](layout.md#python-support).
- Network access to the Git host, with read access to each managed
  repository. For SSH, a key that the host accepts.

On Windows, `python` can be an alias that opens the Microsoft Store. If
`python --version` does not print a version, use `py` in place of
`python` in the commands below.

## Quick start

From the host checkout, check what bootstrap would do, then run it:

```sh
python scripts/bootstrap.py --dry-run
python scripts/bootstrap.py
```

The script finds the host from its own location, so it gives the same
result from any working directory, for example
`python path/to/opentlv-workspace/scripts/bootstrap.py`.

A fresh run clones every managed repository and exits with status `0`.
Running it again changes nothing: each checkout is reported as
`existing checkout, skipped`, and the exit status is still `0`.

Open the result in VS Code with `code opentlv.code-workspace`, as described
in [open the editor workspace](development.md#open-the-editor-workspace).

## Where the checkouts go

Each managed repository is cloned into `<parent>/<directory>`, where
`<parent>` is the directory that contains the host checkout and
`<directory>` is the entry's directory in
[`repositories.toml`](../repositories.toml):

```text
<parent>/
├── opentlv-workspace/   the host, under any directory name
└── <directory>/         one checkout per inventory entry
```

The [workspace layout](layout.md#workspace-layout) and
[ownership](layout.md#ownership) rules explain why the checkouts are
siblings and which repository owns each file. Changes inside a managed
checkout belong to that repository.

## Choosing HTTPS or SSH

New clones use HTTPS remotes by default. Pass `--transport ssh` to clone
with SSH remotes instead:

```sh
python scripts/bootstrap.py --transport ssh
```

| Transport | Remote of a new clone | Use when |
| --- | --- | --- |
| `https` (default) | `https://<host>/<owner>/<name>.git` | Read access is enough, or Git has a credential helper for the host. |
| `ssh` | `git@<host>:<owner>/<name>.git` | An SSH key is registered with the host. |

The transport applies only to repositories that bootstrap clones. An
existing checkout is valid with either kind of remote, so you can mix them,
and bootstrap never rewrites a remote. To check SSH access to GitHub before
cloning, run `ssh -T git@github.com`.

Git can ask for credentials or a key passphrase on the terminal during a
clone. Bootstrap does not time out, so it waits for the answer.

## Options

| Option | Effect |
| --- | --- |
| `--dry-run` | Inspects every checkout path and reports what it found. Clones nothing, changes no files, and needs no network access. |
| `--transport {https,ssh}` | Remote form for new clones. The default is `https`. |
| `--git PATH` | Git executable to use. By default, bootstrap searches the absolute directories on `PATH`, never the current directory. |
| `--root ROOT` | Host checkout to bootstrap. The default is the checkout that contains the script. |
| `-h`, `--help` | Prints the usage and exits. |

## Reading the output

Standard output starts with the host checkout, the parent directory, the
Git executable and version, and the transport. Each managed repository
follows in inventory order with its checkout path, remote, and status:

```text
Managed repositories:
  github.com/OpenTLV/opentlv
    checkout: /home/me/src/opentlv
    remote:   https://github.com/OpenTLV/opentlv.git
    status:   cloned
Bootstrapped 2 managed repositories: 2 cloned, 0 skipped, 0 conflicting, 0 failed, 0 not cloned.
```

The statuses are `cloned`, `existing checkout, skipped`,
`conflict, left unchanged`, `clone failed`, and `missing, not cloned`. A
dry run reports `missing`, `existing checkout, left unchanged`, or
`conflict`. Each status is defined in
[bootstrap results](inventory.md#bootstrap-results).

Problems are written to standard error, one line per repository, starting
with `error:` and followed by the repository, the path, what is wrong, and a
fix. The last error line says what to do next.

| Exit status | Meaning |
| --- | --- |
| `0` | Every managed checkout is valid. With `--dry-run`, nothing conflicts. |
| `1` | The inventory or Git is invalid, a path conflicts, or a clone failed. |
| `2` | Usage error, such as an unknown option. |

## Safety guarantees

Bootstrap is designed to be safe to run on a workspace that already holds
your work:

- It never removes, moves, renames, or overwrites anything.
- It never fetches, pulls, resets, checks out, or changes the remotes of an
  existing checkout. Uncommitted changes, untracked files, and the current
  branch do not matter, so a dirty checkout of the right repository is
  valid.
- It inspects every path before it clones anything. If any path conflicts,
  it clones nothing, so a conflict found during that inspection never
  leaves a partly prepared workspace. A clone that fails later does not
  stop the others, so the repositories that cloned successfully stay in
  place, and the next run clones only what is still missing.
- It clones only into a path where nothing exists, checks again just
  before cloning, and verifies the new checkout afterwards.
- Its messages never repeat Git's output or credentials from a remote URL.
- It reads only `repositories.toml` from the host and never changes the
  host checkout.

[Existing checkouts](inventory.md#existing-checkouts) and
[cloning missing checkouts](inventory.md#cloning-missing-checkouts) define
these rules in full.

## Recovering from problems

Fix the reported problem, then run bootstrap again. Valid checkouts are
skipped, so repeating the run is always safe, and repositories that were
blocked or failed are cloned on the next run.

Bootstrap never deletes data, and recovery does not need to either. When a
path must be cleared, move or rename it, inspect it, and delete it later
only once you are sure it holds nothing you need. For example, with
`<path>` replaced by the reported checkout path:

```sh
mv <path> <path>.old
```

In PowerShell, use `Rename-Item <path> <name>.old`.

### Conflicts

A conflict means something other than a valid checkout of the entry is at
the path. Common messages and fixes:

| Message contains | Cause | Fix |
| --- | --- | --- |
| `is not a Git checkout`, `is not a directory`, `is a bare repository` | Another file or directory occupies the path. | Move it aside. |
| `under a name that differs from the inventory directory` | The directory name differs only in case, for example `OpenTLV` for `opentlv`. | Rename it to the exact directory name from the inventory. |
| `is a symbolic link, junction, or other alias` | The path points elsewhere. | Replace the link with the checkout itself, or move the link aside. |
| `is a directory inside the Git checkout` | The path is a subdirectory of another repository. | Move it aside. |
| `without the remote 'origin'` | The checkout has no `origin` remote. | Run the `git remote add origin` command from the message if the checkout holds that repository. |
| `which identifies <other repository>` | `origin` points to a different repository. | See [checkouts with a fork as `origin`](#checkouts-with-a-fork-as-origin), or move the checkout aside if it belongs to another project. |

### Checkouts with a fork as `origin`

Bootstrap requires `origin` to identify the repository in the inventory. A
checkout cloned from a personal fork has the fork as `origin`, which is a
conflict. Keep the fork and add the inventory repository as `origin`
without touching any branch or commit:

```sh
git -C <path> remote rename origin fork
git -C <path> remote add origin https://github.com/<owner>/<name>.git
```

Use the remote shown for the entry in the bootstrap output. If your
branches track the fork, they keep tracking it under its new name.

### Failed clones

A failed clone is reported with the exit status of `git clone`, and the
message says whether Git left anything at the path. Other repositories are
still cloned. Common causes are no network access, missing credentials or
SSH key, no read access to the repository, and a `url.<base>.insteadOf`
setting in your Git configuration that redirects the remote.

Bootstrap does not show Git's output. To see Git's error message, run the
following with the remote shown for the entry. It reads from the remote
only and changes no files:

```sh
git ls-remote <remote>
```

If the message says that data was left at the path, inspect it and move
it aside before running bootstrap again. A clone that succeeded but failed
verification, for example because an `insteadOf` rewrite points `origin`
elsewhere, is also left in place for you to inspect.

### Inventory and Git problems

If the inventory is invalid or Git cannot be found or run, bootstrap
reports every problem and changes nothing. Fix the inventory with
`python scripts/check_inventory.py`, described in
[validation](inventory.md#validation). Install Git or pass its location
with `--git`.

## Cloning by hand

You can clone a managed repository without bootstrap. From the host
checkout, for each inventory entry:

```sh
git clone https://<host>/<owner>/<name>.git ../<directory>
```

Use `git@<host>:<owner>/<name>.git` for SSH. Clone into the exact
`directory` from the entry, keep the remote name `origin`, and run
`python scripts/bootstrap.py --dry-run` afterwards to check that every
checkout is valid.

## Validating locally

- `python scripts/bootstrap.py --dry-run` checks an existing workspace
  without network access. It exits with `0` when every path is missing or
  a valid checkout.
- The bootstrap tests are part of the workspace test suite and run offline
  against temporary Git repositories. They ignore your Git configuration
  and credentials, refuse remotes other than local paths, and never inspect
  or change your managed checkouts. Run the suite, which also checks the
  skips, with:

  ```sh
  python scripts/run_tests.py
  ```

  [Running the suite](testing.md#running-the-suite) shows how to run only
  some of the tests. The pre-commit
  [local checks](development.md#run-the-local-checks) do not run the tests.

To try a full bootstrap without touching your own workspace, clone the host
into an empty scratch directory outside any other Git checkout and run the
script from that clone. Its managed checkouts are created next to the
scratch clone, and you can remove the whole scratch directory afterwards.
