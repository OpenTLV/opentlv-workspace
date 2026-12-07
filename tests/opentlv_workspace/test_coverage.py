# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Classify the runtime contract of each managed repository."""

from __future__ import annotations

import unittest

from opentlv_workspace.core_smoke import CORE_IDENTITY
from opentlv_workspace.coverage import (
    COMMUNITY_IDENTITY,
    RUNTIME_CONTRACTS,
    RuntimeContract,
    runtime_contract,
)
from opentlv_workspace.inventory import INVENTORY_FILE, read_inventory
from tests.support import REPOSITORY_ROOT


class RuntimeContractTest(unittest.TestCase):
    def test_community_repository_has_no_runtime_contract(self) -> None:
        self.assertEqual(COMMUNITY_IDENTITY, "github.com/OpenTLV/.github")
        self.assertIs(runtime_contract(COMMUNITY_IDENTITY), RuntimeContract.NONE)

    def test_core_runtime_contract_is_the_core_smoke(self) -> None:
        self.assertEqual(CORE_IDENTITY, "github.com/OpenTLV/opentlv")
        self.assertIs(runtime_contract(CORE_IDENTITY), RuntimeContract.CORE_SMOKE)

    def test_only_core_has_a_runtime_contract(self) -> None:
        self.assertEqual(
            {
                identity
                for identity, contract in RUNTIME_CONTRACTS.items()
                if contract is not RuntimeContract.NONE
            },
            {CORE_IDENTITY},
        )

    def test_identities_are_compared_case_insensitively(self) -> None:
        self.assertIs(
            runtime_contract("github.com/opentlv/.GITHUB"), RuntimeContract.NONE
        )

    def test_unclassified_repository_has_no_known_contract(self) -> None:
        for identity in ("github.com/OpenTLV/other", "github.com/Fork/.github", ""):
            with self.subTest(identity=identity):
                self.assertIsNone(runtime_contract(identity))

    def test_every_managed_repository_is_classified(self) -> None:
        # A repository added to the inventory needs a contract in the same
        # pull request, or full integration fails.
        inventory = read_inventory(
            REPOSITORY_ROOT / INVENTORY_FILE,
            source=INVENTORY_FILE,
            host_directory=REPOSITORY_ROOT.name,
        )
        self.assertTrue(inventory.valid, inventory.diagnostics)
        identities = [item.identity for item in inventory.repositories]
        self.assertEqual(sorted(identities), sorted(RUNTIME_CONTRACTS))


if __name__ == "__main__":
    unittest.main()
