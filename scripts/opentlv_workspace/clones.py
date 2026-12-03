# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Clone the managed repositories whose checkout path is missing.

Only a target that inspection classified as missing is cloned, and only if
its path is still missing immediately before the clone. The clone writes
to the explicit target path and is then inspected with the same rules as an
existing checkout, so a successful clone is one that a later run accepts.
The rules are defined in the "Cloning missing checkouts" section of
docs/inventory.md.

Nothing is ever removed. When a clone fails or the result does not pass
inspection, whatever Git left at the path stays there for the contributor
to inspect. Diagnostics never repeat the output of Git, which can contain
credentials; a failed clone is reported by its exit status only.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from opentlv_workspace.bootstrap import Plan, Target
from opentlv_workspace.checkouts import CheckoutState, CheckoutStatus, inspect_checkout
from opentlv_workspace.diagnostics import Diagnostic
from opentlv_workspace.git import GitError, clone_git

_LEFT_IN_PLACE = (
    "it was left in place for inspection; move it aside before bootstrap "
    "clones the repository again"
)


class CloneState(StrEnum):
    """The outcome of cloning one missing target."""

    CLONED = "cloned"
    FAILED = "failed"


@dataclass(frozen=True)
class CloneResult:
    """The outcome for one target; ``problem`` explains a failure."""

    target: Target
    state: CloneState
    problem: str | None = None

    @property
    def diagnostic(self) -> Diagnostic | None:
        """The failure as a diagnostic, or ``None`` if there is none."""
        if self.problem is None:
            return None
        return Diagnostic(
            self.target.repository.identity, str(self.target.path), self.problem
        )


def clone_missing(
    plan: Plan, statuses: Sequence[CheckoutStatus]
) -> tuple[CloneResult, ...]:
    """Clone every target in ``statuses`` that is missing, in their order.

    ``statuses`` comes from :func:`opentlv_workspace.checkouts.inspect_checkouts`
    for ``plan``. Existing checkouts and conflicts are not touched and get no
    result. A failed clone does not stop the clones that follow it.
    """
    return tuple(
        clone_repository(status.target, plan.git.executable)
        for status in statuses
        if status.state is CheckoutState.MISSING
    )


def clone_repository(target: Target, git: Path) -> CloneResult:
    """Clone ``target.url`` to ``target.path`` with the Git executable ``git``.

    ``target.path`` must be absolute, as
    :func:`opentlv_workspace.bootstrap.plan_bootstrap` builds it. If the path
    exists when this function is called, nothing is cloned.
    """
    if _exists(target.path):
        return _failed(
            target,
            "appeared after it was inspected and was not cloned; run bootstrap "
            "again to check it",
        )
    try:
        result = clone_git(git, target.url, target.path)
    except GitError as error:
        return _failed(target, f"cannot be cloned: {error}{_leftover(target)}")
    if result.returncode != 0:
        return _failed(
            target,
            f"cannot be cloned: git clone failed with exit status "
            f"{result.returncode}{_leftover(target)}",
        )
    status = inspect_checkout(target, git)
    if status.state is CheckoutState.EXISTING:
        return CloneResult(target, CloneState.CLONED)
    if status.state is CheckoutState.MISSING:
        return _failed(target, "does not exist although git clone reported success")
    return _failed(
        target,
        f"was cloned but failed verification: {status.problem}; the clone "
        "was left in place",
    )


def _exists(path: Path) -> bool:
    try:
        os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        # The path cannot be inspected, so it is treated as present and
        # never written to.
        return True
    return True


def _leftover(target: Target) -> str:
    if _exists(target.path):
        return f"; Git left data at the path, and {_LEFT_IN_PLACE}"
    return "; nothing was created at the path"


def _failed(target: Target, problem: str) -> CloneResult:
    return CloneResult(target, CloneState.FAILED, problem)
