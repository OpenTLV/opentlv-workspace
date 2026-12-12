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
check that fails is reported. :func:`verify` also returns what each check
observed, so that a provenance report can tell a check that passed from one
that failed or never ran. Verification fails closed: a missing path,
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
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from opentlv_workspace.checkouts import (
    CheckoutState,
    CheckoutStatus,
    Target,
    inspect_checkout,
)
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


class Check(StrEnum):
    """A check of checkout verification, in the order the checks run."""

    CHECKOUT = "checkout"
    ORIGIN = "origin"
    REVISION = "revision"
    HIDDEN_CHANGES = "hidden-changes"
    CLEAN_WORK_TREE = "clean-work-tree"


class Outcome(StrEnum):
    """The outcome of one check."""

    PASSED = "passed"
    FAILED = "failed"
    NOT_RUN = "not-run"


@dataclass(frozen=True)
class Verification:
    """The result of :func:`verify` and what its checks observed.

    ``failed`` is the check that failed, or ``None`` if every check passed.
    The checks after it did not run. ``origin`` is the identity that the URL
    of ``origin`` reduces to and ``revision`` the commit at ``HEAD``; each is
    ``None`` if verification stopped before it could be read.
    """

    status: CheckoutStatus
    failed: Check | None = None
    origin: str | None = None
    revision: str | None = None

    @property
    def verified(self) -> bool:
        """Whether every check passed."""
        return self.failed is None

    def outcome(self, check: Check) -> Outcome:
        """Return whether ``check`` passed, failed, or did not run."""
        return check_outcome(tuple(Check), self.failed, check)


def check_outcome(
    checks: Sequence[Check], failed: Check | None, check: Check
) -> Outcome:
    """Return the outcome of ``check`` if the run of ``checks`` stopped at ``failed``.

    The checks run in the order of ``checks`` and stop at the first one that
    fails, so the checks before ``failed`` passed and those after it did not
    run. If ``failed`` is ``None``, every check passed.
    """
    if failed is None:
        return Outcome.PASSED
    position, stop = checks.index(check), checks.index(failed)
    if position < stop:
        return Outcome.PASSED
    return Outcome.FAILED if position == stop else Outcome.NOT_RUN


def verify(target: Target, revision: str, git: Path) -> Verification:
    """Verify the checkout of ``target`` against the pinned ``revision``.

    ``git`` is the Git executable. The status is
    :attr:`CheckoutState.EXISTING` only if every check passes,
    :attr:`CheckoutState.MISSING` if nothing exists at the path, and
    :attr:`CheckoutState.CONFLICT` with a ``problem`` that names the first
    check that failed otherwise.
    """
    status = inspect_checkout(target, git)
    origin = status.origin
    if status.state is not CheckoutState.EXISTING:
        failed = Check.ORIGIN if status.work_tree else Check.CHECKOUT
        return Verification(status, failed, origin)
    path = target.path
    actual: str | None = None
    failed = Check.REVISION
    try:
        actual, problem = read_head(
            path, git, f"check out the pinned commit {revision}, or {_ALTERNATIVE}"
        )
        if actual is not None and actual != revision:
            problem = (
                f"is at {actual}, not at the pinned commit {revision}; "
                f"integration never moves a checkout. Check out the pinned "
                f"commit, or {_ALTERNATIVE}"
            )
        if problem is None:
            failed = Check.HIDDEN_CHANGES
            problem = hidden_problem(
                path,
                git,
                f"clear the flags and turn off sparse checkout, or {_ALTERNATIVE}",
            )
        if problem is None:
            failed = Check.CLEAN_WORK_TREE
            problem = change_problem(
                path,
                git,
                "integration never cleans a checkout. Commit, stash, or move "
                f"them aside, or {_ALTERNATIVE}",
            )
    except GitError as error:
        problem = f"cannot be verified with Git: {error}"
    if problem is None:
        return Verification(status, None, origin, actual)
    conflict = CheckoutStatus(
        target, CheckoutState.CONFLICT, problem, status.work_tree, origin
    )
    return Verification(conflict, failed, origin, actual)


def read_head(path: Path, git: Path, advice: str) -> tuple[str | None, str | None]:
    """Return the commit at ``HEAD`` of the checkout ``path``, or a problem.

    ``advice`` follows the problem if ``HEAD`` names no commit. A command
    that cannot run or does not finish raises :class:`GitError`.
    """
    result = _query(git, path, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    if result.returncode != 0:
        return None, (
            f"has no commit checked out: git rev-parse failed with exit status "
            f"{result.returncode}; {advice}"
        )
    actual = result.stdout.strip()
    if not _OBJECT_NAME.fullmatch(actual):
        return None, "cannot be verified: git rev-parse printed unexpected output"
    return actual, None


def hidden_problem(path: Path, git: Path, advice: str) -> str | None:
    """Return a problem if a tracked path of ``path`` is hidden from Git status.

    ``advice`` follows the problem if paths are marked assume-unchanged or
    skip-worktree.
    """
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
        f"to them; {advice}"
    )


def change_problem(
    path: Path, git: Path, advice: str, *, ignore_submodules: str = "none"
) -> str | None:
    """Return a problem if ``path`` has uncommitted changes or untracked files.

    Ignored files are allowed. ``advice`` follows the problem if changes are
    found. ``ignore_submodules`` is passed to ``git status`` and overrides
    every ``ignore`` setting: ``none`` reports the changes of submodules,
    and ``all`` leaves them to :func:`gitlink_problem` and to the
    verification of each submodule checkout.
    """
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
        f"--ignore-submodules={ignore_submodules}",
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
    return f"has uncommitted changes: {found}, such as {entries[0][3:]!r}; {advice}"


def gitlink_problem(path: Path, git: Path, advice: str) -> str | None:
    """Return a problem if the index of ``path`` differs from ``HEAD``.

    The comparison overrides every submodule ``ignore`` setting, so a staged
    Gitlink change is reported even where ``git status`` hides it. Changes
    in submodule work trees are not compared. ``advice`` follows the problem.
    """
    result = _query(
        git,
        path,
        "diff-index",
        "--cached",
        "--name-only",
        "-z",
        "--no-renames",
        "--ignore-submodules=none",
        "HEAD",
        "--",
    )
    if result.returncode != 0:
        return _failed("diff-index", result.returncode)
    staged = _entries(result.stdout)
    if not staged:
        return None
    return (
        f"has staged changes against HEAD: {_count(len(staged), 'path')}, such "
        f"as {staged[0]!r}; Gitlink changes count even where an ignore "
        f"setting hides them from git status; {advice}"
    )


def _query(git: Path, path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return query_git(git, path, *args, options=READ_ONLY_OPTIONS)


def _entries(output: str) -> list[str]:
    return [item for item in output.split("\0") if item]


def _failed(name: str, returncode: int) -> str:
    return f"cannot be verified: git {name} failed with exit status {returncode}"


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"
