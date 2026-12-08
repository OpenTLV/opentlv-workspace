# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Check out the pinned commits as new sibling checkouts.

The sibling scenario of pinned integration only verifies the checkouts
next to the host checkout and never creates one. To run full integration
from a fresh host checkout, as the hosted workflow does, these checkouts
must first exist at the pinned commits. The rules are defined in the
"Pinned sibling checkouts" section of docs/integration.md.

Every sibling path must be new. If anything exists at one of them, every
such path is reported and no Git command runs, so an existing checkout is
never changed. Otherwise each pinned commit is checked out with the
commands and isolation settings of the remote scenario, from
:func:`opentlv_workspace.selection.checkout_pinned`, and verified with the
same contract as a sibling checkout. A failure does not stop the
repositories that follow it. Nothing is ever removed: whatever a failed
checkout left stays in place for inspection.
"""

from __future__ import annotations

from dataclasses import dataclass

from opentlv_workspace.selection import (
    IntegrationPlan,
    SelectedCheckout,
    checkout_pinned,
    path_exists,
)

EXISTING_PATH = (
    "already exists and was not changed; pinned sibling checkouts are created "
    "only at new paths. Use the existing checkout at its pinned commit, or "
    "start from a new parent directory"
)
NOT_CHECKED_OUT = "was not checked out, because another sibling path already exists"


@dataclass(frozen=True)
class SiblingCheckouts:
    """The sibling checkouts of every pinned repository, in inventory order.

    ``created`` tells whether any Git command ran. It is ``False`` when a
    sibling path already existed, so that nothing was changed.
    """

    checkouts: tuple[SelectedCheckout, ...]
    created: bool

    @property
    def valid(self) -> bool:
        """Whether every pinned commit was checked out and verified."""
        return all(checkout.problem is None for checkout in self.checkouts)


def checkout_pinned_siblings(plan: IntegrationPlan) -> SiblingCheckouts:
    """Check out every pinned commit next to the host checkout of ``plan``.

    Each repository is checked out at ``<parent>/<inventory directory>``,
    where ``<parent>`` is the parent of the host checkout, detached at its
    pinned commit and with ``origin`` set to the remote URL of the plan's
    transport. If any of these paths exists, nothing is checked out.
    """
    parent = plan.host.parent
    paths = [
        (component, parent / component.repository.directory)
        for component in plan.components
    ]
    existing = {path for _, path in paths if path_exists(path)}
    if existing:
        return SiblingCheckouts(
            tuple(
                SelectedCheckout(
                    component,
                    path,
                    EXISTING_PATH if path in existing else NOT_CHECKED_OUT,
                )
                for component, path in paths
            ),
            created=False,
        )
    return SiblingCheckouts(
        tuple(checkout_pinned(component, path, plan.git) for component, path in paths),
        created=True,
    )
