<!--
SPDX-FileCopyrightText: 2026 Marek Cingel
SPDX-License-Identifier: MIT
-->

# Repository layout and Python support

This document defines where workspace files belong and which Python versions
workspace scripts and contributor tooling support. Later changes add files
in these locations and must keep this contract, or update it in the same
pull request.

## Repository layout

| Path | Contents |
| --- | --- |
| `scripts/` | Workspace scripts, run directly with `python scripts/<name>.py` from any working directory. Scripts use only the Python standard library. |
| `scripts/opentlv_workspace/` | Shared modules imported by the scripts. The directory is a plain package, not an installed distribution. |
| `tests/` | Workspace-owned automated tests. They mirror the module structure under `scripts/` and cover workspace scripts only. |
| `tests/fixtures/` | Static test data, if a test ever needs a file that it cannot generate. The suite currently creates all of its data, including Git repositories, in temporary directories and needs no network access. See [test layout](testing.md#test-layout). |
| `repos/` | One Git submodule per managed repository, as described in [submodule layout](#submodule-layout). Nothing else belongs here. |
| `docs/` | Contributor and maintainer documentation for the workspace. |
| `.github/` | Repository-local GitHub configuration, such as CI workflows. Without local community files, the organization defaults apply. See the [governance record](governance.md). |
| `LICENSES/` | License texts named by their SPDX identifiers, such as `MIT.txt`. See [licensing metadata](licensing.md). |
| Repository root | `README.md`, `CHANGELOG.md`, `LICENSE`, `REUSE.toml`, the submodule declarations `.gitmodules`, the multi-root VS Code workspace `opentlv.code-workspace`, and repository-wide configuration files for formatting, Git, and contributor tooling. |
| `.venv/` | Optional local contributor environment. It is never committed. |
| `build/` | Local scratch output, such as test logs and reports. It is never committed. |

## Workspace layout

The workspace checkout is the host. Each managed OpenTLV repository is a
Git submodule of the host, under `repos/`:

```text
opentlv-workspace/       the host, this repository, under any directory name
├── .gitmodules          one entry per managed repository
├── opentlv.code-workspace
└── repos/
    └── <name>/          one submodule per managed repository
```

The [`.gitmodules`](../.gitmodules) file and the Gitlinks that the host
commit records are the only list of the managed repositories and the only
record of their reviewed revisions. A Gitlink is the entry of a submodule
in the host tree: it names exactly one commit of the managed repository.
The [development guide](development.md#set-up-the-submodules) describes
how to initialize the submodules and open them together in an editor.

### Ownership

Each file has one owner, and changes go through the owner's issues and
pull requests:

| What | Owner | Rule |
| --- | --- | --- |
| `.gitmodules` | This repository | The single authoritative list of managed repositories. Change it only as described in [changing the managed repositories](#changing-the-managed-repositories). |
| The Gitlinks under `repos/` | This repository | The reviewed revision of each managed repository. Change a Gitlink only as described in [reviewing and changing pins](integration.md#reviewing-and-changing-pins). |
| `opentlv.code-workspace` | This repository | Derived from `.gitmodules`. Its roots must match the submodules, which `python scripts/check_layout.py` verifies. |
| Everything inside a submodule checkout | The managed repository | Source code, builds, tests, dependencies, CI, editor settings, and history belong to that repository and follow its own contribution rules. The workspace never modifies them. |

Workspace documentation, scripts, and configuration must not keep a second
list of managed repositories. They link to `.gitmodules` or read it. The
changelog is the exception, because its entries record what each change
did.

The workspace never builds, tests, or installs dependencies for a managed
repository, and its scripts and tests do not import component code. The
only exception is the [Core smoke](integration.md#core-smoke), which builds
the pinned Core revision in a temporary directory.

## Submodule layout

The submodule layout is defined by two parts of a host commit, which
workspace tools always read from Git objects, never from the work tree:

- `.gitmodules`, read from the commit or from the index with
  `git config --blob`, declares each managed repository.
- The Gitlinks, read with `git ls-tree` from a commit or `git ls-files`
  from the index, pin each managed repository to one commit.

A local `ignore` setting, an initialized or missing submodule checkout, and
the state of the files inside it therefore never change what the tools
read. The rules are implemented in
`scripts/opentlv_workspace/submodules.py`.

### Entries

`.gitmodules` contains only `submodule` sections. Comments are allowed.
Each section declares one managed repository, written as `git submodule
add` writes it, followed by `ignore = all`:

```ini
[submodule "repos/opentlv"]
    path = repos/opentlv
    url = https://github.com/OpenTLV/opentlv.git
    ignore = all
```

Each entry has exactly these keys, each set once:

| Key | Rule |
| --- | --- |
| `path` | `repos/<name>`, where `<name>` is the repository name of `url`, written exactly as in the URL. It is a directory directly under `repos/`, and it follows the [directory rules](#submodule-directory). |
| `url` | The canonical HTTPS URL `https://<host>/<owner>/<name>.git` of the repository. Its parts follow the [repository identity](#repository-identity) rules. |
| `ignore` | `all`. See [why `ignore = all`](#why-ignore--all). |

The submodule name, the quoted part of the section header, equals `path`.
Any other section or key, including `branch`, `update`, `shallow`, and
`fetchRecurseSubmodules`, makes the file invalid. A tool rejects the whole
file rather than ignoring a key it does not know. At least one submodule
is declared.

The URL is always the canonical HTTPS URL, so the file is the same for
every contributor and every CI runner. A contributor who prefers SSH sets
other clone URLs in the `.git/config` of their own host checkout, never in
`.gitmodules`, as [clone over SSH](development.md#clone-over-ssh)
describes.

### Gitlinks

Every entry has exactly one Gitlink at its `path`, and every Gitlink has an
entry. The Gitlink names the full 40-digit commit SHA that integration
uses, as [revisions](integration.md#revisions) describes. A path with an
unresolved merge conflict is reported until the conflict is resolved.

### Ordering

Entries are sorted in ascending order by `path`, compared after conversion
to lowercase. The fixed order keeps tool output deterministic and changes
easy to review. Tools that report on repositories process them in
`.gitmodules` order.

### Why `ignore = all`

`ignore = all` keeps an initialized submodule that is on another commit, or
that has local changes, from appearing in `git status`, `git diff`, and
`git commit -a` of the host. Contributors can therefore work on a component
branch inside `repos/<name>` without the host reporting a change they never
meant to commit, and a commit of the host never changes a pin by accident.

The setting hides changes, so it has three consequences that the workspace
handles explicitly:

- `git add` skips a submodule with `ignore = all`. Stage a reviewed Gitlink
  with `git add --force -- repos/<name>`. See
  [reviewing submodule changes](#reviewing-submodule-changes).
- The staged file list that pre-commit uses omits Gitlink-only changes, so
  the `check-layout` hook always runs instead of matching file names.
- Integration never trusts `git status` of the host for the submodules. It
  checks the host for staged Gitlink changes with
  `git diff-index --cached --ignore-submodules=none HEAD`, and verifies
  each submodule checkout on its own, as
  [checkout verification](integration.md#checkout-verification) describes.

## Repository identity

The host, owner, and name of the `url` together identify a repository, for
example `github.com/OpenTLV/opentlv`. Write each value as the host displays
it. Identities are compared case-insensitively, because host names and
GitHub owner and repository names are case-insensitive. Two entries must not
have the same identity.

| Part | Rule |
| --- | --- |
| Host | Lowercase DNS host name without a scheme, port, or user name, such as `github.com`. |
| Owner | ASCII letters, digits, and hyphens. Must not start or end with a hyphen. |
| Name | ASCII letters, digits, `.`, `_`, and `-`. Must not be `.` or `..`, and must not end with `.git`. |

The identity does not depend on the transport. Tools derive the remote URL
from the identity when they need one:

| Transport | Remote URL |
| --- | --- |
| HTTPS | `https://<host>/<owner>/<name>.git` |
| SSH | `git@<host>:<owner>/<name>.git` |

To check whether a checkout belongs to a repository, a tool reduces its
remote URL to an identity first. An HTTPS URL and an SSH URL for the same
repository, with or without the `.git` suffix, have the same identity. The
workspace scripts accept these remote forms:

| Form | Example |
| --- | --- |
| HTTPS URL | `https://github.com/OpenTLV/opentlv.git` |
| SSH URL | `ssh://git@github.com/OpenTLV/opentlv.git` |
| SCP-style SSH | `git@github.com:OpenTLV/opentlv.git` |

A remote reduces to an identity as follows:

- The host is converted to lowercase and must follow the host rule. A port
  is accepted only if it is the default port of the transport, `443` for
  HTTPS and `22` for SSH.
- The path must be exactly `<owner>/<name>`. One `.git` suffix, in any
  case, and one trailing `/` are removed. The owner and name must then
  follow their rules.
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

## Submodule directory

The directory of a submodule, the `<name>` in `repos/<name>`, is the
repository name. It must also work as a directory name on Linux, macOS, and
Windows:

- It is a single path component directly under `repos/`.
- It uses only ASCII letters, digits, `.`, `_`, and `-`. It must not start
  with `-`, which Git and other tools could read as an option, and must not
  end with `.`, which Windows removes.
- It is not a Windows reserved device name, such as `CON`, `NUL`, `COM1`, or
  `LPT1`, with or without an extension.
- It is unique among entries when compared case-insensitively, because the
  default file systems on Windows and macOS are case-insensitive.

## Editor workspace

[`opentlv.code-workspace`](../opentlv.code-workspace) at the repository root
is a multi-root VS Code workspace derived from `.gitmodules`. Sort the
entire `folders` array by its displayed `name` in ascending order, ignoring
case. The host participates under the fixed name `opentlv-workspace` with
path `.`. Each managed root uses its directory under `repos/` as its name
and its submodule path, `repos/<name>`, as its path.

VS Code resolves relative paths against the directory that contains the
workspace file, so the roots resolve wherever the host is checked out. The
file is plain JSON without comments, and `folders` is its only key. It
contains no settings, tasks, launch configurations, or extension
recommendations, so it never overrides a component's own build or editor
configuration and holds no machine-specific paths. Keep personal settings in
VS Code user settings.

The root of a submodule that is not initialized appears in VS Code as an
empty folder. The other roots still open.

## Reviewing submodule changes

Because of [`ignore = all`](#why-ignore--all), the usual commands do not
show a changed Gitlink. Use these instead:

| Task | Command |
| --- | --- |
| Stage a Gitlink at the commit checked out in `repos/<name>` | `git add --force -- repos/<name>` |
| Show staged Gitlink changes | `git diff --cached --ignore-submodules=none --submodule=log` |
| Show which submodule checkouts are not at their Gitlink | `git submodule status` |
| Show every change, including hidden ones | `git status --ignore-submodules=none` |
| Compare the Gitlinks of two host commits | `git diff --ignore-submodules=none --submodule=log <old> <new> -- repos/` |

`git submodule status` marks a checkout that is not at its Gitlink with
`+` and a submodule that is not initialized with `-`.

## Changing the managed repositories

Which repositories the workspace manages is a scope decision. Propose a
change in an issue before editing `.gitmodules`. In the pull request:

1. Add the submodule with
   `git submodule add -- https://<host>/<owner>/<name>.git repos/<name>`,
   or remove it with `git rm -- repos/<name>`.
2. For an added submodule, set `ignore = all` with
   `git config --file .gitmodules submodule.repos/<name>.ignore all`, check
   out its reviewed first revision inside `repos/<name>`, chosen as in
   [reviewing and changing pins](integration.md#reviewing-and-changing-pins),
   and stage `.gitmodules` and the Gitlink with
   `git add --force -- .gitmodules repos/<name>`. Keep the
   [ordering](#ordering).
3. Update the `folders` array of `opentlv.code-workspace` and sort all roots
   by display name as described in [editor workspace](#editor-workspace).
4. Add or remove the runtime contract of the repository in
   `scripts/opentlv_workspace/coverage.py`, as described in
   [coverage](integration.md#coverage). Full integration fails for a pinned
   repository without one.
5. Record the change in the [changelog](../CHANGELOG.md).
6. Run the [validation](#validation) and fix every reported problem. Then
   run the remaining [local checks](development.md#run-the-local-checks).

After the change is merged, contributors initialize an added submodule as
described in [set up the submodules](development.md#set-up-the-submodules).
Git keeps the repository of a removed submodule under `.git/modules/`;
contributors remove it by hand if they no longer need it.

## Validation

`scripts/check_layout.py` checks `.gitmodules` and the Gitlinks against
every rule in [submodule layout](#submodule-layout), and checks that the
editor workspace lists exactly the roots that the submodules require:

```sh
python scripts/check_layout.py
```

By default it reads the index, as the next commit will record it. Pass
`--revision <sha>` to check a commit instead, as CI does for the commit
under test. Pass `--root <path>` to check another host checkout, and
`--git <path>` to use another Git executable.

The script reads `.gitmodules`, the Gitlinks, and
`opentlv.code-workspace` from the same Git objects, the index or the commit
of `--revision`, and never from the work tree, so its result describes
exactly the next commit or the checked commit. An unstaged change is
therefore not checked until it is staged. The script uses only the Python
standard library and needs no network access and no initialized
submodule. It finds the host checkout from its own
location, so it gives the same result from any working directory.

The script prints one line for each problem, naming the file, the entry or
root, and the rule that failed, and reports every problem in one run. The
exit status is `0` if the layout is valid, `1` if it finds a problem or Git
cannot be found, and `2` for a usage error. While the submodules are
invalid, the script checks only the structure of the editor workspace,
because the expected roots are unknown.

The `check-layout` pre-commit hook runs the script on every commit. See
[contributor tooling](tooling.md#running-the-checks).

## Formatting and line endings

Repository-wide settings at the root keep text files consistent across
platforms:

- `.editorconfig` sets UTF-8, LF line endings, a final newline, no trailing
  whitespace, and space indentation of two columns, or four for Python.
- `.gitattributes` stores text files with LF line endings and checks them
  out with LF on every platform, overriding a local `core.autocrlf`
  setting. Windows batch files use CRLF. Images, archives, wheels, and PDFs
  are marked binary, so Git never converts, diffs, or merges them as text.
- `.gitignore` excludes the local `.venv/` environment, `.env` files, `build/`
  output, Python bytecode, tool caches, and coverage reports. Keep personal
  editor and operating system files in a global excludes file instead.

When adding a binary file type, mark it in `.gitattributes` in the same
pull request. Before opening a pull request, run `git diff --check` against
the base branch to find whitespace errors.

## Python support

The runtime and contributor contracts are separate. They currently share
the same minimum version, and either minimum can be raised independently.

| Contract | Applies to | Minimum | Third-party packages |
| --- | --- | --- | --- |
| Runtime | Running anything under `scripts/` | CPython 3.11 | None |
| Contributor | Running the workspace tests and quality tools | CPython 3.11 | Pinned contributor tools for the quality checks, installed only into a virtual environment. The tests use only the standard library |

Supported versions are every CPython feature release from the minimum up to
the newest stable release: a problem on any of them is a bug. Pre-release
versions and other Python implementations are not supported. Configuration
that targets a Python version, such as linter and type checker settings,
uses the runtime minimum. Scripts may use standard library modules that are
available in the minimum version.

Supported is not the same as tested. CI runs the workspace tests only with
CPython 3.11 on Linux, and Full integration only with CPython 3.11; newer
releases are tested only in local runs. Because the scripts are written for
the minimum and use only the standard library, a newer release can break
them only by changing or removing something they use. Such a break is
found by a local run or reported by a user, not by CI.
[Tested platforms and Python releases](testing.md#tested-platforms-and-python-releases)
lists what each kind of run covers.

### Basis for the minimum

On 2026-11-27, [Python 3.10](https://peps.python.org/pep-0619/) had reached
end of life on 2026-10-01. [Python 3.11](https://peps.python.org/pep-0664/)
was the oldest release still receiving security fixes, with end of life
planned for October 2027.

On the same day, the [PyPI JSON API](https://docs.pypi.org/api/json/) reported
the following `Requires-Python` metadata for the latest releases of candidate
contributor tools. The pinned set is selected separately.

| Tool | Version | `Requires-Python` |
| --- | --- | --- |
| `pre-commit` | 4.7.0 | `>=3.11` |
| `zizmor` | 1.33.1 | `>=3.11` |
| `check-jsonschema` | 0.39.0 | `>=3.11` |
| `pymarkdownlnt` | 0.9.42 | `>=3.11.0` |
| `pytest` | 9.2.0 | `>=3.10` |
| `mypy` | 2.4.1 | `>=3.10` |
| `reuse` | 6.3.0 | `>=3.10` |
| `yamllint` | 1.38.0 | `>=3.10` |
| `codespell` | 2.4.3 | `>=3.9` |
| `ruff` | 0.17.6 | `>=3.7` |
| `actionlint-py` | 1.7.12.25 | `>=3.7` |

Python 3.11 satisfies every listed tool. Python 3.10 would also exclude
several of them.

### Raising a minimum

Raise a minimum in a dedicated pull request when the current minimum
reaches end of life, or when a pinned contributor tool drops it. Update this
document, the configuration that targets the minimum, and the CPython
version of every workflow, including the `tests` job. Record the change in
the changelog.

## Clean checkout setup

A clean checkout needs [Git](https://git-scm.com/) and a supported CPython
release. The [development guide](development.md#set-up-a-clean-checkout)
gives the commands to clone the repository, check the interpreter, and
create the contributor environment on each platform.

### Runtime dependencies

Running workspace scripts needs only Git and a supported Python. Run them
with the system interpreter. Nothing is installed from PyPI, and no
virtual environment is required. The workspace tests have the same
requirements.

### Contributor dependencies

The quality checks use pinned tools that are installed into a local
virtual environment in `.venv/`, never into the system interpreter.
[Contributor tooling](tooling.md) lists the tools and how their pins are
updated.

Contributor tools must not become runtime dependencies, and neither set may
install dependencies of a managed repository.
