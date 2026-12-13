<!--
SPDX-FileCopyrightText: 2026 Marek Cingel
SPDX-License-Identifier: MIT
-->

# Developing the workspace

This guide takes a contributor from a clean checkout to passing local
checks and a ready pull request. It applies only to OpenTLV/opentlv-workspace.
The shared [contribution guidelines] define branch names, commit messages,
pull requests, labels, and changelog entries for every OpenTLV repository.

Setting up the workspace needs no component builds, toolchains, or
dependencies of a managed repository. The workspace never builds, tests, or
installs them; see [repository layout](layout.md).

## Prerequisites

- [Git](https://git-scm.com/).
- A supported CPython release with `pip` and `venv`. The minimum is
  CPython 3.11; see [Python support](layout.md#python-support).
- Network access to GitHub to clone and to initialize the submodules, and
  to PyPI to install the pinned contributor tools. The checks themselves run
  offline.

On Windows, the `python` command can be an alias that opens the Microsoft
Store. Use the `py` launcher described in [Using Python on Windows] if
`python --version` does not print a version. On Debian and Ubuntu, install
the `python3-venv` package, or the package for the specific version, such
as `python3.11-venv`.

## Set up a clean checkout

Clone the repository and check the interpreter. The local checks need
only the host checkout, so the submodules can be
[initialized later](#set-up-the-submodules):

```sh
git clone https://github.com/OpenTLV/opentlv-workspace.git
cd opentlv-workspace
python --version
```

Create a virtual environment in `.venv/`, which Git ignores, and activate
it:

| Shell | Commands |
| --- | --- |
| Linux and macOS | `python -m venv .venv` then `. .venv/bin/activate` |
| Windows PowerShell | `python -m venv .venv` then `.venv\Scripts\Activate.ps1` |
| Windows Command Prompt | `python -m venv .venv` then `.venv\Scripts\activate.bat` |
| Git Bash on Windows | `python -m venv .venv` then `. .venv/Scripts/activate` |

If PowerShell refuses to run the activation script, allow local scripts for
the current session with
`Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned`. See
[about Execution Policies].

With the environment active, install the hash-locked tools, verify their
dependencies, and install the Git hook:

```sh
python -m pip install --require-hashes --only-binary=:all: -r requirements-dev.txt
python -m pip check
pre-commit install
```

The install changes nothing outside `.venv/`. `pre-commit install` adds a
hook to `.git/hooks/` that runs the checks on every commit. The hook runs
the tools from the active environment, so activate it before committing,
including from an editor.

## Run the local checks

Run every check on the whole repository:

```sh
pre-commit run --all-files
```

A clean checkout passes every check. Hooks for file types that the
repository does not contain yet, such as symbolic links, report
`(no files to check)`.

- pre-commit selects files that Git tracks. Stage new files with `git add`
  before a full run so that they are checked. The `reuse` check is the
  exception and also checks untracked files that Git does not ignore.
- A hook that fixes a file, such as trailing whitespace or a missing final
  newline, fails the run. Review the change, stage it, and run the checks
  again.
- To run one check, pass its hook ID, for example
  `pre-commit run reuse --all-files`.

The checks include the [layout validation](layout.md#validation) but not
the workspace tests, which take several minutes. Run the tests explicitly
before opening a pull request. Both commands use only the standard library
and also run without the virtual environment:

```sh
python scripts/run_tests.py
python scripts/check_layout.py
```

The tests create every Git repository in a temporary directory, ignore your
Git configuration, credentials, and `GIT_*` variables, and refuse remotes
other than local paths, so they never contact a server or change your
checkouts. New tests that run Git call `isolate_git()` from
`tests/support.py` first; fixture commands fail outside it.

Some tests run only on Windows or only on Linux and macOS, so a run reports
a few skipped tests. The [workspace testing guide](testing.md) describes
how to run part of the suite, the test layout and fixture conventions, the
coverage a change must include, the expected skips, and the platforms and
Python versions the suite has been validated on.

[Contributor tooling](tooling.md#running-the-checks) lists every hook and
its configuration. Before opening a pull request, also run
`git diff --check origin/<target>` against its target branch to find
whitespace errors that the change introduces.

On a pull request, the `PR` workflow runs the same pre-commit checks, and
the `Tests` workflow runs the layout check and the tests on Linux with
CPython 3.11 only. The same job checks each push to `main` and to the
[temporary `develop` branch](ci.md#temporary-develop-branch), and can be
run on demand.
See [continuous integration](ci.md). CI does not run the tests on Windows,
macOS, or newer Python releases, so a change to platform-specific code,
such as Git discovery, checkout inspection, or path handling, needs a local
run on each platform it affects; see
[tested platforms and Python releases](testing.md#tested-platforms-and-python-releases).
Record the checks you ran locally and their results, with the platform and
Python version, in the pull request, separately from the CI results.

## Set up the submodules

Each managed repository is a Git submodule under `repos/`, pinned to its
reviewed commit; see [submodule layout](layout.md#submodule-layout). To
work on the workspace together with the managed repositories, initialize
the submodules from the host checkout:

```sh
git submodule update --init
```

Git clones each repository from the canonical HTTPS URL in `.gitmodules`
and checks out the pinned commit with a detached `HEAD`. To clone over SSH,
see [clone over SSH](#clone-over-ssh) before you initialize.

To initialize only some submodules, name their paths, for example
`git submodule update --init --checkout -- repos/opentlv`. The workspace needs no
nested submodules, so `--recursive` is not needed. Each managed repository
has its own contributor setup, which the workspace does not install.

Run `git submodule update --init` without paths only in a fresh clone,
before you work in any submodule. In a workspace that is already set up,
it also moves every initialized submodule to its pin and detaches a
branch you are working on. To initialize a submodule that was added
later, name its path. To move initialized submodules to new pins, follow
[synchronize the pins](#synchronize-the-pins).

### Clone over SSH

`.gitmodules` always names the canonical HTTPS URLs. To clone over SSH,
set the SSH URL of a submodule in the `.git/config` of your host checkout
before Git clones it. Changing a URL never moves a checkout; only the
clone at the end of each procedure below checks out a commit. The
commands run in Git Bash or another POSIX shell, from the host checkout.

In a fresh clone, before any submodule is initialized, copy the URLs with
`git submodule init`, change them, and then clone every submodule:

```sh
git submodule init
git config --file .gitmodules --get-regexp '\.url$' |
  while read -r key url; do
    git config "$key" "git@github.com:${url#https://github.com/}"
  done
git submodule update --checkout
```

The `origin` of each submodule is then its SSH URL, which
[checkout verification](integration.md#checkout-verification) accepts
like the HTTPS URL. This changes only this host checkout.

In a workspace that is already set up, never run these commands again,
because `git submodule update` without paths moves every initialized
submodule. Instead:

- For a submodule that was added later, set its URL and initialize only
  that path. Git keeps a URL that is already set:

  ```sh
  git config submodule.repos/<name>.url git@github.com:<owner>/<name>.git
  git submodule update --init --checkout -- repos/<name>
  ```

- `git submodule sync` resets the URLs in `.git/config` and the `origin`
  of each initialized submodule to the HTTPS URLs of `.gitmodules`, without
  moving a checkout. Avoid it, or restore the SSH URLs afterwards without
  cloning or checking out anything:

  ```sh
  git config --file .gitmodules --get-regexp '\.url$' |
    while read -r key url; do
      ssh="git@github.com:${url#https://github.com/}"
      path=${key#submodule.}
      path=${path%.url}
      git config "$key" "$ssh"
      if [ -e "$path/.git" ]; then
        git -C "$path" remote set-url origin "$ssh"
      fi
    done
  ```

  The submodule name equals its path, as
  [entries](layout.md#entries) requires, so `path` is the directory of
  the submodule.

You can instead rewrite the URLs for every repository on your machine with
a global setting. It changes every HTTPS URL of the OpenTLV organization
that Git uses for you, in every repository, not only in the workspace:

```sh
git config --global url."git@github.com:OpenTLV/".insteadOf "https://github.com/OpenTLV/"
```

Remove it again with
`git config --global --unset url."git@github.com:OpenTLV/".insteadOf`.

### Work in a submodule

A submodule checkout is an ordinary Git repository with its own branches
and remotes. To work on a component, create a branch inside
`repos/<name>` and push it to that repository, following its own
contribution rules. The host does not show the change: `.gitmodules` sets
`ignore = all`, so `git status` of the host stays clean while a submodule
is on another commit or has local changes. See
[why `ignore = all`](layout.md#why-ignore--all).

- `git submodule status` lists each submodule with its checked-out commit
  and marks one that is not at its Gitlink with `+`.
- `git submodule update --checkout -- repos/<name>` returns a submodule to
  its pinned commit with a detached `HEAD`. Like `git checkout`, it keeps uncommitted
  changes, or refuses if they conflict with the pinned commit. Run it only
  for a submodule whose current branch and changes you have checked, as
  [synchronize the pins](#synchronize-the-pins) describes.
- Changing a pin is a reviewed change of the host. Stage it with
  `git add --force -- repos/<name>` and follow
  [reviewing and changing pins](integration.md#reviewing-and-changing-pins).
  Only the exact path of a submodule stages its Gitlink: `git add .`,
  `git add --all`, `git add --force repos/`, and `git commit -a` leave the
  pins unchanged. Check the staged pins before every host commit with
  `git diff --cached --ignore-submodules=none --submodule=log`.

Nothing in the workspace updates a submodule for you. The scripts only
read the submodules, and no hook or workflow of the workspace moves,
detaches, or resets a development checkout. Keep it that way in your own
configuration: do not set `submodule.recurse` to `true` in the host and do
not pass `--recurse-submodules` to `git pull`, `git checkout`, or
`git switch` there. Either makes Git move every initialized submodule to
the new pins on its own and detaches the branch you work on.

### Synchronize the pins

Pull the host without touching the submodules, whatever your local Git
configuration says:

```sh
git pull --no-recurse-submodules
```

A submodule whose pin changed then stays where it was and is marked with
`+` by `git submodule status`. Moving it to the new pin is your decision
for each submodule:

1. List the pins that the pull changed, with the commits between the old
   and the new pin:

   ```sh
   git diff --ignore-submodules=none --submodule=log ORIG_HEAD HEAD -- repos/
   ```

2. For each changed submodule, check its branch, its uncommitted and
   untracked changes, and the commit it is on:

   ```sh
   git -C repos/<name> status --branch --untracked-files=all
   git -C repos/<name> log --oneline --decorate -1
   ```

3. Keep the work that you want before the submodule moves:

   - Commit changes on a branch and push the branch, or stash them,
     including untracked files, with
     `git -C repos/<name> stash push --include-untracked`.
   - If `HEAD` is detached and has commits that no branch contains, create
     a branch for them first with
     `git -C repos/<name> switch --create <branch>`. A branch keeps its
     commits when the submodule is detached; a detached `HEAD` does not.
   - Leave a submodule on its branch if you are still working there. The
     [existing scenario](integration.md#existing-scenario) then reports it
     while it is not at its pin, which is expected.

4. Move only the submodules you checked, by path. `--checkout` checks out
   the pin even if your configuration sets another update mode, such as
   `rebase` or `merge`, for the submodule:

   ```sh
   git submodule update --checkout -- repos/<name>
   ```

5. Confirm with `git submodule status` that each submodule you moved is
   at its pin, without `+`.

A submodule that the pull added is initialized with
`git submodule update --init --checkout -- repos/<name>`; to clone it over
SSH, set its URL first as [clone over SSH](#clone-over-ssh) describes. A
removed submodule stays on disk until you delete it.

## Open the editor workspace

[`opentlv.code-workspace`](../opentlv.code-workspace) is the editor entry
point. Open it in VS Code with **File > Open Workspace from File**, or from
the host checkout with:

```sh
code opentlv.code-workspace
```

The window shows the host and one root per submodule. The root of a
submodule that is not initialized appears as an empty folder, and the other
roots still work, so the file is usable with only the host checked out.

- Each root is a separate Git repository. Commit a change in the repository
  that owns the file; see [ownership](layout.md#ownership). The workspace
  pre-commit hooks run only for commits in the host.
- The workspace file contains no settings. Each root keeps its own editor
  configuration, and personal settings belong in VS Code user settings.
- Do not save settings, tasks, or launch configurations into
  `opentlv.code-workspace`. Validation rejects any key other than
  `folders`.

## Make a change

1. Create a branch from the current `main` as described in the
   [contribution guidelines]. Work on the Git submodule migration of
   [#111] branches from `develop` instead and targets it with the pull
   request until the migration is merged into `main`; see
   [temporary develop branch](governance.md#temporary-develop-branch).
2. Follow the [formatting and line endings](layout.md#formatting-and-line-endings)
   settings. An editor with [EditorConfig](https://editorconfig.org/)
   support applies most of them.
3. Give each new file an SPDX header, or list it in `REUSE.toml` if it
   cannot carry one. See [licensing metadata](licensing.md).
4. Add notable changes to the `Unreleased` section of the
   [changelog](../CHANGELOG.md). Write each entry as a single line, prepend
   it to its category, and end it with the issue number, for example `(#16)`.
5. To add or remove a managed repository, follow
   [changing the managed repositories](layout.md#changing-the-managed-repositories).
   It also updates the editor workspace.
6. Run the [local checks](#run-the-local-checks), sign your commits, and
   open a pull request that follows the shared template. The
   [governance record](governance.md#merging-to-main) describes how changes
   reach `main`.

## Reference

| Document | Covers |
| --- | --- |
| [Repository layout and Python support](layout.md) | Where files belong, the submodule layout and its validation with `scripts/check_layout.py`, repository identity, the editor workspace, ownership, how to change the managed repositories, supported Python versions, and the runtime and contributor dependency contracts |
| [Pinned integration](integration.md) | The pinned revisions, the workspace revision, the existing and remote checkout scenarios and their verification, provenance reports from `scripts/check_integration.py`, full integration of both scenarios with `scripts/run_full_integration.py`, the coverage it gives each repository, and its aggregated report, the Core smoke with `scripts/run_core_smoke.py`, how to reproduce full integration locally and in CI, the release snapshot of `scripts/release_snapshot.py`, and how pins are reviewed and changed |
| [Migrating from 0.1 to 0.2](migration-0.2.md) | Moving a 0.1 sibling workspace to the submodule layout |
| [Workspace testing](testing.md) | Running the tests, test layout, fixture conventions, coverage expectations, integration test ownership, platform assumptions, expected skips, and validated platforms |
| [Contributor tooling](tooling.md) | Pinned tools, every pre-commit hook, CI commands, and how to update the pins |
| [Continuous integration](ci.md) | The PR, Tests, Workflow analyzers, Full integration, and Release workflows, the release gate of `scripts/release_gate.py`, their check names, failure propagation, security controls, analyzer and action pins, and suppression rules |
| [Release verification](release-verification.md) | Independent verification of the signed tag, GitHub Release metadata, Full integration artifacts, snapshot attestations, and public source ZIP |
| [Licensing metadata](licensing.md) | SPDX file headers, `REUSE.toml`, and third-party material |
| [Repository governance](governance.md) | Inherited community policies, merge rules, and verified GitHub settings |

The organization's [contribution guidelines], [code of conduct], [support
guide], and [security policy] apply unchanged. This repository has no local
community files that replace them.

[contribution guidelines]: https://github.com/OpenTLV/.github/blob/main/CONTRIBUTING.md
[code of conduct]: https://github.com/OpenTLV/.github/blob/main/CODE_OF_CONDUCT.md
[support guide]: https://github.com/OpenTLV/.github/blob/main/SUPPORT.md
[security policy]: https://github.com/OpenTLV/opentlv-workspace/security/policy
[Using Python on Windows]: https://docs.python.org/3/using/windows.html
[about Execution Policies]: https://learn.microsoft.com/powershell/module/microsoft.powershell.core/about/about_execution_policies
[#111]: https://github.com/OpenTLV/opentlv-workspace/issues/111
