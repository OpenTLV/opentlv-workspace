# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

from __future__ import annotations

import unittest
from pathlib import Path
from unittest import mock

from opentlv_workspace import orchestration
from opentlv_workspace.bootstrap import Plan, Target
from opentlv_workspace.checkouts import CheckoutState, CheckoutStatus
from opentlv_workspace.clones import CloneResult, CloneState
from opentlv_workspace.git import Git
from opentlv_workspace.inventory import Repository
from opentlv_workspace.orchestration import (
    Outcome,
    RepositoryResult,
    count,
    run_bootstrap,
)
from opentlv_workspace.remotes import Transport

PARENT = Path("/work").resolve()
GIT = Path("/usr/bin/git")


def target(name: str) -> Target:
    return Target(
        Repository("github.com", "OpenTLV", name, name),
        PARENT / name,
        f"https://github.com/OpenTLV/{name}.git",
    )


EXISTING = target("existing")
CONFLICT = target("conflict")
CLONED = target("cloned")
FAILING = target("failing")


def plan(*targets: Target) -> Plan:
    return Plan(PARENT / "host", PARENT, Transport.HTTPS, Git(GIT, "test"), targets)


def fake_clone(target: Target, git: Path) -> CloneResult:
    if target is FAILING:
        return CloneResult(target, CloneState.FAILED, "cannot be cloned")
    return CloneResult(target, CloneState.CLONED)


class RunBootstrapTest(unittest.TestCase):
    def run_with(
        self, *statuses: CheckoutStatus
    ) -> tuple[list[RepositoryResult], mock.MagicMock]:
        targets = tuple(status.target for status in statuses)
        with mock.patch.object(
            orchestration, "clone_repository", side_effect=fake_clone
        ) as clone:
            results = list(run_bootstrap(plan(*targets), statuses))
        return results, clone

    def test_mixed_outcomes_in_inventory_order(self) -> None:
        results, clone = self.run_with(
            CheckoutStatus(FAILING, CheckoutState.MISSING),
            CheckoutStatus(EXISTING, CheckoutState.EXISTING),
            CheckoutStatus(CLONED, CheckoutState.MISSING),
        )
        self.assertEqual(
            results,
            [
                RepositoryResult(FAILING, Outcome.FAILED, "cannot be cloned"),
                RepositoryResult(EXISTING, Outcome.SKIPPED),
                RepositoryResult(CLONED, Outcome.CLONED),
            ],
        )
        # A failed clone does not stop the clones that follow it.
        self.assertEqual(
            [call.args for call in clone.call_args_list],
            [(FAILING, GIT), (CLONED, GIT)],
        )
        self.assertEqual(count(results, Outcome.FAILED), 1)
        self.assertEqual(count(results, Outcome.CONFLICT), 0)
        diagnostic = results[0].diagnostic
        assert diagnostic is not None
        self.assertEqual(
            str(diagnostic),
            f"github.com/OpenTLV/failing: {FAILING.path}: cannot be cloned",
        )
        self.assertIsNone(results[1].diagnostic)

    def test_conflict_blocks_every_clone(self) -> None:
        results, clone = self.run_with(
            CheckoutStatus(CLONED, CheckoutState.MISSING),
            CheckoutStatus(EXISTING, CheckoutState.EXISTING),
            CheckoutStatus(CONFLICT, CheckoutState.CONFLICT, "is not a checkout"),
        )
        clone.assert_not_called()
        self.assertEqual(
            results,
            [
                RepositoryResult(CLONED, Outcome.NOT_CLONED),
                RepositoryResult(EXISTING, Outcome.SKIPPED),
                RepositoryResult(CONFLICT, Outcome.CONFLICT, "is not a checkout"),
            ],
        )
        self.assertIsNone(results[0].diagnostic)

    def test_valid_checkouts_are_skipped_without_cloning(self) -> None:
        results, clone = self.run_with(
            CheckoutStatus(EXISTING, CheckoutState.EXISTING),
            CheckoutStatus(CLONED, CheckoutState.EXISTING),
        )
        clone.assert_not_called()
        self.assertEqual(
            [result.outcome for result in results], [Outcome.SKIPPED, Outcome.SKIPPED]
        )

    def test_results_are_yielded_as_each_clone_finishes(self) -> None:
        statuses = (
            CheckoutStatus(CLONED, CheckoutState.MISSING),
            CheckoutStatus(FAILING, CheckoutState.MISSING),
        )
        with mock.patch.object(
            orchestration, "clone_repository", side_effect=fake_clone
        ) as clone:
            results = run_bootstrap(plan(CLONED, FAILING), statuses)
            self.assertEqual(next(results).outcome, Outcome.CLONED)
            self.assertEqual(clone.call_count, 1)
            self.assertEqual(next(results).outcome, Outcome.FAILED)
            self.assertEqual(clone.call_count, 2)


if __name__ == "__main__":
    unittest.main()
