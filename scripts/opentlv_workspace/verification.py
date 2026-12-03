# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Verify that a checkout holds exactly the pinned source of a repository.

Pinned integration uses a checkout only if it passes every check of the
"Checkout verification" section of docs/integration.md, in this order:

1. It is an existing checkout of the repository, by the read-only rules of
   :mod:`opentlv_workspace.checkouts`, including an ``origin`` remote that
   identifies the repository.
2. ``HEAD`` is the pinned commit, compared by its full object name.
3. No tracked file is marked assume-unchanged or skip-worktree, because Git
   does not report changes to such files.
4. The work tree and index have no changes against ``HEAD`` and there are
   no untracked files. Ignored files are allowed.

Both pinned integration scenarios use this one contract, and the first
check that fails is reported. Verification fails closed: a missing path,
a Git command that fails, times out, or prints unexpected output, and a
mismatch all make the checkout unusable.

Verification is read-only. It runs only ``git rev-parse``,
``git remote``, ``git remote get-url``, ``git ls-files``, and
``git status``. The commands of checks 2 to 4 run with
:data:`READ_ONLY_OPTIONS`: ``--no-optional-locks``, so ``git status``
does not refresh the index, with replace objects disabled,
so that the commit and tree are the ones that the object names identify,
and with the file system monitor turned off, so that no monitor hook or
daemon starts. Nothing is fetched, reset, checked out, or cleaned, also
when verification fails. Diagnostics never repeat the output of Git, which
can contain credentials, except for the commit name and the paths of
changed files.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from opentlv_workspace.bootstrap import Target
from opentlv_workspace.checkouts import CheckoutState, CheckoutStatus, inspect_checkout
from opentlv_workspace.git import GitError, query_git

# Global options of every verification command after the inspection.
READ_ONLY_OPTIONS = (
    "--no-replace-objects",
    "--no-optional-locks",
    "-c",
    "core.fsmonitor=false",
)

_OBJECT_NAME = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")

# One entry of git status --porcelain=v1 -z without renames: two status
# letters, a space, and the path, which may contain any character but NUL.
_STATUS_ENTRY = re.compile(r"(?P<code>[ MTADRCU?!]{2}) (?P<path>.+)", re.DOTALL)

_ALTERNATIVE = "use the remote scenario"


def verify_checkout(target: Target, revision: str, git: Path) -> CheckoutStatus:
    """Verify the checkout of ``target`` against the pinned ``revision``.

    ``git`` is the Git executable. The result is
    :attr:`CheckoutState.EXISTING` only if every check passes,
    :attr:`CheckoutState.MISSING` if nothing exists at the path, and
    :attr:`CheckoutState.CONFLICT` with a ``problem`` that names the first
    check that failed otherwise.
    """
    status = inspect_checkout(target, git)
    if status.state is not CheckoutState.EXISTING:
        return status
    path = target.path
    try:
        problem = (
            _revision_problem(path, revision, git)
            or _hidden_problem(path, git)
            or _change_problem(path, git)
        )
    except GitError as error:
        problem = f"cannot be verified with Git: {error}"
    if problem is None:
        return status
    return CheckoutStatus(target, CheckoutState.CONFLICT, problem)


def _revision_problem(path: Path, revision: str, git: Path) -> str | None:
    result = _query(git, path, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    if result.returncode != 0:
        return (
            f"has no commit checked out: git rev-parse failed with exit status "
            f"{result.returncode}; check out the pinned commit {revision}, or "
            f"{_ALTERNATIVE}"
        )
    actual = result.stdout.strip()
    if not _OBJECT_NAME.fullmatch(actual):
        return "cannot be verified: git rev-parse printed unexpected output"
    if actual != revision:
        return (
            f"is at {actual}, not at the pinned commit {revision}; integration "
            f"never moves a checkout. Check out the pinned commit, or "
            f"{_ALTERNATIVE}"
        )
    return None


def _hidden_problem(path: Path, git: Path) -> str | None:
    # ls-files -v tags assume-unchanged entries with a lowercase letter and
    # skip-worktree entries, as in a sparse checkout, with "S".
    result = _query(git, path, "ls-files", "-v", "-z")
    if result.returncode != 0:
        return _failed("ls-files", result.returncode)
    hidden = []
    for item in _entries(result.stdout):
        tag, separator, name = item.partition(" ")
        if len(tag) != 1 or not separator:
            return "cannot be verified: git ls-files printed unexpected output"
        if tag.islower() or tag == "S":
            hidden.append(name)
    if not hidden:
        return None
    return (
        f"has {_count(len(hidden), 'tracked path')} marked assume-unchanged or "
        f"skip-worktree, such as {hidden[0]!r}, so Git does not report changes "
        f"to them; clear the flags and turn off sparse checkout, or "
        f"{_ALTERNATIVE}"
    )


def _change_problem(path: Path, git: Path) -> str | None:
    # The options override the configuration that would hide untracked
    # files or submodule changes, or add a branch line to the output.
    result = _query(
        git,
        path,
        "status",
        "--porcelain=v1",
        "-z",
        "--no-branch",
        "--no-renames",
        "--untracked-files=all",
        "--ignore-submodules=none",
    )
    if result.returncode != 0:
        return _failed("status", result.returncode)
    entries = _entries(result.stdout)
    if not entries:
        return None
    matches = [_STATUS_ENTRY.fullmatch(item) for item in entries]
    codes = [match["code"] for match in matches if match and match["code"] != "  "]
    if len(codes) != len(entries):
        return "cannot be verified: git status printed unexpected output"
    untracked = codes.count("??")
    changed = len(entries) - untracked
    found = " and ".join(
        part
        for part in (
            _count(changed, "changed tracked path") if changed else "",
            _count(untracked, "untracked path") if untracked else "",
        )
        if part
    )
    return (
        f"has uncommitted changes: {found}, such as {entries[0][3:]!r}; "
        f"integration never cleans a checkout. Commit, stash, or move them "
        f"aside, or {_ALTERNATIVE}"
    )


def _query(git: Path, path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return query_git(git, path, *args, options=READ_ONLY_OPTIONS)


def _entries(output: str) -> list[str]:
    return [item for item in output.split("\0") if item]


def _failed(name: str, returncode: int) -> str:
    return f"cannot be verified: git {name} failed with exit status {returncode}"


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"
