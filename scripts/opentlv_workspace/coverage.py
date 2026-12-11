# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Classify the runtime contract of each managed repository.

Checkout verification shows that integration has the reviewed source of a
repository. Runtime coverage shows that this source also works, and only
a repository whose owner supports a runtime check can have it. The rules
are defined in the "Coverage" section of docs/integration.md:

- The community repository, ``github.com/OpenTLV/.github``, has no runtime
  contract. Integration verifies its checkout and never runs anything from
  it: no script, workflow, hook, or build file.
- The Core repository, ``github.com/OpenTLV/opentlv``, has the Core smoke
  of :mod:`opentlv_workspace.core_smoke` as its runtime contract.
- Corpus, Probe, and TestLab receive checkout verification only.

Every managed repository must be classified here. A repository that is
not has no known contract, and full integration fails instead of guessing
what coverage it has.
"""

from __future__ import annotations

from enum import StrEnum

from opentlv_workspace.core_smoke import CORE_IDENTITY

# The community repository, which holds the organization's shared
# community files and workflows.
COMMUNITY_IDENTITY = "github.com/OpenTLV/.github"

# Where the classification is kept, for diagnostics.
COVERAGE_SOURCE = "scripts/opentlv_workspace/coverage.py"


class RuntimeContract(StrEnum):
    """The runtime check that the owner of a repository supports."""

    # Checkout provenance is the only coverage the repository can have.
    NONE = "none"
    # scripts/run_core_smoke.py builds, installs, and runs Core.
    CORE_SMOKE = "core-smoke"


# The contract of each managed repository, keyed by repository identity.
RUNTIME_CONTRACTS: dict[str, RuntimeContract] = {
    COMMUNITY_IDENTITY: RuntimeContract.NONE,
    CORE_IDENTITY: RuntimeContract.CORE_SMOKE,
    "github.com/OpenTLV/opentlv-corpus": RuntimeContract.NONE,
    "github.com/OpenTLV/opentlv-probe": RuntimeContract.NONE,
    "github.com/OpenTLV/opentlv-testlab": RuntimeContract.NONE,
}


def runtime_contract(identity: str) -> RuntimeContract | None:
    """Return the runtime contract of ``identity``, or ``None`` if unknown.

    Identities are compared case-insensitively, as the inventory compares
    them to find the matching entry.
    """
    for known, contract in RUNTIME_CONTRACTS.items():
        if known.casefold() == identity.casefold():
            return contract
    return None
