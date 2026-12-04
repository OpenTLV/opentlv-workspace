# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Classify the paths where bootstrap expects managed checkouts.

Each target path is missing, an existing checkout of the inventory entry,
or a conflict that bootstrap must not touch. The rules are defined in the
"Existing checkouts" section of docs/inventory.md.

Inspection is read-only. It reads directory entries and runs only
``git rev-parse``, ``git remote``, and ``git remote get-url``, which neither
contact a remote nor change a repository, so an existing checkout keeps its
branch, index, work tree, and uncommitted changes.

Diagnostics never repeat the error output of Git, which can contain values
from local configuration, such as remote URLs with credentials. A failed
command is reported by its name and exit status only.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from opentlv_workspace.bootstrap import Plan, Target
from opentlv_workspace.diagnostics import Diagnostic
from opentlv_workspace.git import GitError, query_git
from opentlv_workspace.remotes import RemoteError, parse_remote, redact_remote

ORIGIN = "origin"

_MOVE_ASIDE = "move it aside so that bootstrap can clone the repository here"


class CheckoutState(StrEnum):
    """What bootstrap found at the path of a managed checkout."""

    MISSING = "missing"
    EXISTING = "existing"
    CONFLICT = "conflict"


@dataclass(frozen=True)
class CheckoutStatus:
    """The state of one target path; ``problem`` explains a conflict.

    ``work_tree`` tells whether the path is a real directory at the root of
    a Git work tree, so that the ``origin`` remote was checked. ``origin``
    is the identity that the URL of ``origin`` reduces to, if it could be
    read, also when it identifies another repository. It never contains the
    URL itself, which can contain credentials.
    """

    target: Target
    state: CheckoutState
    problem: str | None = None
    work_tree: bool = False
    origin: str | None = None

    @property
    def diagnostic(self) -> Diagnostic | None:
        """The conflict as a diagnostic, or ``None`` if there is none."""
        if self.problem is None:
            return None
        return Diagnostic(
            self.target.repository.identity, str(self.target.path), self.problem
        )


def inspect_checkouts(plan: Plan) -> tuple[CheckoutStatus, ...]:
    """Classify the path of every target in ``plan``, in inventory order."""
    return tuple(
        inspect_checkout(target, plan.git.executable) for target in plan.targets
    )


def inspect_checkout(target: Target, git: Path) -> CheckoutStatus:
    """Classify the path of ``target`` with the Git executable ``git``.

    ``target.path`` must be the resolved parent directory joined with the
    entry's directory, as :func:`opentlv_workspace.bootstrap.plan_bootstrap`
    builds it.
    """
    try:
        os.lstat(target.path)
    except FileNotFoundError:
        return CheckoutStatus(target, CheckoutState.MISSING)
    except OSError as error:
        return CheckoutStatus(
            target,
            CheckoutState.CONFLICT,
            f"cannot be inspected: {error.strerror or error}",
        )
    work_tree = False
    origin: str | None = None
    try:
        problem = _work_tree_problem(target, git)
        if problem is None:
            work_tree = True
            problem, origin = _origin_problem(target, git)
    except GitError as error:
        problem = f"cannot be inspected with Git: {error}"
    state = CheckoutState.EXISTING if problem is None else CheckoutState.CONFLICT
    return CheckoutStatus(target, state, problem, work_tree, origin)


def count(statuses: Sequence[CheckoutStatus], state: CheckoutState) -> int:
    """Return how many of ``statuses`` are in ``state``."""
    return sum(1 for status in statuses if status.state is state)


def _work_tree_problem(target: Target, git: Path) -> str | None:
    path = target.path
    problem = _alias_problem(target)
    if problem is not None:
        return problem
    if not path.is_dir():
        return f"exists but is not a directory; {_MOVE_ASIDE}"
    return _root_problem(path, git)


def _alias_problem(target: Target) -> str | None:
    path = target.path
    name = target.repository.directory
    try:
        names = os.listdir(path.parent)
    except OSError as error:
        return f"cannot list the parent directory: {error.strerror or error}"
    if name not in names:
        # On a case-insensitive file system the path exists under a name
        # that differs only in case, which the editor workspace and tools
        # on other systems would not find.
        actual = next((item for item in names if item.lower() == name.lower()), None)
        found = "" if actual is None else f" as {actual!r}"
        return (
            f"exists{found} under a name that differs from the inventory "
            f"directory {name!r}; rename it to {name!r}"
        )
    resolved = os.path.realpath(path)
    if os.path.normcase(resolved) != os.path.normcase(str(path)):
        return (
            f"is a symbolic link, junction, or other alias of {resolved}; "
            "bootstrap accepts only a real directory at this path. Replace the "
            "alias with the checkout itself, or move it aside so that bootstrap "
            "can clone the repository here"
        )
    return None


def _root_problem(path: Path, git: Path) -> str | None:
    result = query_git(
        git,
        path,
        "rev-parse",
        "--is-bare-repository",
        "--is-inside-git-dir",
        "--is-inside-work-tree",
        "--show-cdup",
    )
    if result.returncode != 0:
        return (
            f"is not a Git checkout (git rev-parse failed with exit status "
            f"{result.returncode}); {_MOVE_ASIDE}"
        )
    lines = result.stdout.splitlines()
    flags = lines[:3]
    if len(flags) != 3 or any(flag not in ("true", "false") for flag in flags):
        return "cannot be inspected: git rev-parse printed unexpected output"
    bare, inside_git_dir, inside_work_tree = (flag == "true" for flag in flags)
    if bare:
        return f"is a bare repository, not a checkout with a work tree; {_MOVE_ASIDE}"
    if inside_git_dir or not inside_work_tree:
        return f"is inside a Git directory, not a checkout; {_MOVE_ASIDE}"
    up = lines[3].strip() if len(lines) > 3 else ""
    if up:
        root = os.path.normpath(os.path.join(path, up))
        return (
            f"is a directory inside the Git checkout {root}, not the root of "
            f"its own checkout; {_MOVE_ASIDE}"
        )
    return None


def _origin_problem(target: Target, git: Path) -> tuple[str | None, str | None]:
    """Return the problem with ``origin`` and the identity it reduces to."""
    path = target.path
    listed = query_git(git, path, "remote")
    if listed.returncode != 0:
        return (
            f"cannot list the Git remotes: git remote failed with exit status "
            f"{listed.returncode}"
        ), None
    if ORIGIN not in listed.stdout.splitlines():
        return (
            f"is a Git checkout without the remote {ORIGIN!r}; add it with "
            f"'git -C {path} remote add {ORIGIN} {target.url}' if the checkout "
            f"holds {target.repository.identity}"
        ), None
    # get-url applies url.<base>.insteadOf rewrites, so the URL is the one
    # that Git would use.
    url = query_git(git, path, "remote", "get-url", ORIGIN)
    if url.returncode != 0:
        return (
            f"cannot read the URL of the remote {ORIGIN!r}: git remote get-url "
            f"failed with exit status {url.returncode}"
        ), None
    remote = url.stdout
    try:
        identity = parse_remote(remote)
    except RemoteError as error:
        return (
            f"has the remote {ORIGIN!r} {redact_remote(remote)}, which does not "
            f"identify a repository: {error}"
        ), None
    if not identity.matches(target.repository):
        return (
            f"has the remote {ORIGIN!r} {redact_remote(remote)}, which identifies "
            f"{identity.identity}, not {target.repository.identity}; "
            f"{_MOVE_ASIDE}"
        ), identity.identity
    return None, identity.identity
