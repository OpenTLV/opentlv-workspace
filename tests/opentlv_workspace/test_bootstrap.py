# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

from __future__ import annotations

import contextlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from opentlv_workspace.bootstrap import BootstrapError, Plan, plan_bootstrap
from opentlv_workspace.git import Git
from opentlv_workspace.inventory import Repository
from opentlv_workspace.remotes import Transport
from tests.support import VALID_ENTRIES, entry, inventory_text, make_host, tree

FAKE_GIT = Git(Path("/opt/git/bin/git"), "2.47.1")


class PlanBootstrapTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.parent = Path(self._tmp.name).resolve()

    def plan(self, root: Path, transport: Transport = Transport.HTTPS) -> Plan:
        with mock.patch(
            "opentlv_workspace.bootstrap.discover_git", return_value=FAKE_GIT
        ) as discover:
            plan = plan_bootstrap(root, transport, git=Path("custom-git"))
        discover.assert_called_once_with(Path("custom-git"), search_path=None)
        return plan

    def problems(self, root: Path, **kwargs: object) -> list[str]:
        with self.assertRaises(BootstrapError) as context:
            plan_bootstrap(root, Transport.HTTPS, **kwargs)  # type: ignore[arg-type]
        return [str(item) for item in context.exception.diagnostics]

    def test_targets_follow_inventory_order(self) -> None:
        root = make_host(self.parent)
        plan = self.plan(root)
        self.assertEqual(plan.host, root)
        self.assertEqual(plan.parent, self.parent)
        self.assertIs(plan.git, FAKE_GIT)
        self.assertIs(plan.transport, Transport.HTTPS)
        self.assertEqual(
            [target.repository for target in plan.targets],
            [
                Repository("github.com", "OpenTLV", ".github", ".github"),
                Repository("github.com", "OpenTLV", "opentlv", "opentlv"),
            ],
        )
        self.assertEqual(
            [target.path for target in plan.targets],
            [self.parent / ".github", self.parent / "opentlv"],
        )
        self.assertEqual(
            [target.url for target in plan.targets],
            [
                "https://github.com/OpenTLV/.github.git",
                "https://github.com/OpenTLV/opentlv.git",
            ],
        )

    def test_ssh_transport(self) -> None:
        plan = self.plan(make_host(self.parent), Transport.SSH)
        self.assertEqual(
            [target.url for target in plan.targets],
            [
                "git@github.com:OpenTLV/.github.git",
                "git@github.com:OpenTLV/opentlv.git",
            ],
        )

    def test_independent_of_current_directory(self) -> None:
        root = make_host(self.parent / "a" / "b", name="renamed-host")
        elsewhere = self.parent / "elsewhere"
        elsewhere.mkdir()
        with contextlib.chdir(elsewhere):
            plan = self.plan(Path("..", "a", "b", "renamed-host"))
        self.assertEqual(plan.host, root)
        self.assertEqual(plan.targets[0].path, self.parent / "a" / "b" / ".github")

    def test_rejects_entry_in_actual_host_directory(self) -> None:
        extra = entry(name="renamed-host", directory="RENAMED-HOST")
        root = make_host(
            self.parent,
            name="renamed-host",
            inventory=inventory_text([*VALID_ENTRIES, extra]),
        )
        with mock.patch(
            "opentlv_workspace.bootstrap.discover_git", return_value=FAKE_GIT
        ):
            found = self.problems(root)
        self.assertEqual(len(found), 1)
        self.assertIn("'RENAMED-HOST' is the host checkout directory", found[0])

    def test_reports_inventory_and_git_problems_together(self) -> None:
        root = make_host(self.parent, inventory="version = 1\n")
        before = tree(self.parent)
        found = self.problems(root, git=self.parent / "missing-git")
        self.assertEqual(len(found), 2, found)
        self.assertEqual(
            found[0], "repositories.toml: missing required key 'repositories'"
        )
        self.assertTrue(found[1].startswith("git: --git "), found)
        self.assertIn("does not exist", found[1])
        self.assertEqual(tree(self.parent), before)

    def test_missing_git_on_path(self) -> None:
        root = make_host(self.parent)
        found = self.problems(root, search_path=str(self.parent))
        self.assertEqual(len(found), 1, found)
        self.assertIn("not found in the absolute PATH directories", found[0])

    def test_missing_inventory(self) -> None:
        root = self.parent / "host"
        root.mkdir()
        with mock.patch(
            "opentlv_workspace.bootstrap.discover_git", return_value=FAKE_GIT
        ):
            found = self.problems(root)
        self.assertEqual(
            found,
            [
                "repositories.toml: file not found; "
                "the inventory must exist at the repository root"
            ],
        )

    def test_file_system_root_has_no_parent(self) -> None:
        anchor = Path(self.parent.anchor)
        with mock.patch(
            "opentlv_workspace.bootstrap.discover_git", return_value=FAKE_GIT
        ):
            found = self.problems(anchor)
        self.assertTrue(found[0].startswith("host checkout: "), found)
        self.assertIn("is a file system root", found[0])


if __name__ == "__main__":
    unittest.main()
