# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Combine checkout inspection and cloning into one bootstrap run.

Every target path is inspected before anything is cloned. If any path
conflicts, no repository is cloned, so a run either leaves the parent
directory untouched or works from a complete picture of it. Otherwise each
missing target is cloned in inventory order, and a failed clone does not
stop the clones that follow it.

Each target gets exactly one result, in inventory order. The rules are
defined in the "Bootstrap results" section of docs/inventory.md.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from enum import StrEnum

from opentlv_workspace.bootstrap import Plan, Target
from opentlv_workspace.checkouts import CheckoutState, CheckoutStatus
from opentlv_workspace.clones import CloneState, clone_repository
from opentlv_workspace.diagnostics import Diagnostic


class Outcome(StrEnum):
    """What a bootstrap run did with one target."""

    CLONED = "cloned"
    SKIPPED = "skipped"
    CONFLICT = "conflict"
    FAILED = "failed"
    NOT_CLONED = "not cloned"


@dataclass(frozen=True)
class RepositoryResult:
    """The outcome for one target; ``problem`` explains a conflict or failure."""

    target: Target
    outcome: Outcome
    problem: str | None = None

    @property
    def diagnostic(self) -> Diagnostic | None:
        """The problem as a diagnostic, or ``None`` if there is none."""
        if self.problem is None:
            return None
        return Diagnostic(
            self.target.repository.identity, str(self.target.path), self.problem
        )


def run_bootstrap(
    plan: Plan, statuses: Sequence[CheckoutStatus]
) -> Iterator[RepositoryResult]:
    """Yield the result of every target in ``statuses``, in their order.

    ``statuses`` comes from :func:`opentlv_workspace.checkouts.inspect_checkouts`
    for ``plan`` and covers every target. Existing checkouts are skipped and
    conflicts are reported; neither is changed. Missing targets are cloned
    only if no status is a conflict, and are otherwise reported as not
    cloned. Results are yielded as each clone finishes, so a caller can
    report progress.
    """
    blocked = any(status.state is CheckoutState.CONFLICT for status in statuses)
    for status in statuses:
        target = status.target
        if status.state is CheckoutState.EXISTING:
            yield RepositoryResult(target, Outcome.SKIPPED)
        elif status.state is CheckoutState.CONFLICT:
            yield RepositoryResult(target, Outcome.CONFLICT, status.problem)
        elif blocked:
            yield RepositoryResult(target, Outcome.NOT_CLONED)
        else:
            cloned = clone_repository(target, plan.git.executable)
            if cloned.state is CloneState.CLONED:
                yield RepositoryResult(target, Outcome.CLONED)
            else:
                yield RepositoryResult(target, Outcome.FAILED, cloned.problem)


def count(results: Sequence[RepositoryResult], outcome: Outcome) -> int:
    """Return how many of ``results`` have ``outcome``."""
    return sum(1 for result in results if result.outcome is outcome)
