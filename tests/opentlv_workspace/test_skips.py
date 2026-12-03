# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

from __future__ import annotations

import tempfile
import unittest
from collections.abc import Iterator
from pathlib import Path

from opentlv_workspace.skips import (
    EXPECTED_SKIPS,
    SYMLINK_REASON,
    can_create_symlinks,
    unexpected_skips,
)
from tests.support import REPOSITORY_ROOT

JUNCTION = "tests.opentlv_workspace.test_checkouts.InspectCheckoutTest.test_junction"
SYMLINK = (
    "tests.opentlv_workspace.test_checkouts.InspectCheckoutTest.test_symbolic_link"
)
EXECUTE = (
    "tests.opentlv_workspace.test_git.FindGitTest."
    "test_skips_file_without_execute_permission"
)


def test_ids(suite: unittest.TestSuite) -> Iterator[str]:
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from test_ids(item)
        else:
            yield item.id()


class ExpectedSkipsTest(unittest.TestCase):
    def test_every_expected_skip_names_a_test_of_the_suite(self) -> None:
        suite = unittest.TestLoader().discover(
            str(REPOSITORY_ROOT / "tests"), top_level_dir=str(REPOSITORY_ROOT)
        )
        ids = set(test_ids(suite))
        for item in EXPECTED_SKIPS:
            with self.subTest(test=item.test):
                self.assertIn(item.test, ids)

    def test_every_platform_is_covered(self) -> None:
        platforms = set().union(*(item.platforms for item in EXPECTED_SKIPS))
        self.assertEqual(platforms, {"win32", "linux", "darwin"})


class UnexpectedSkipsTest(unittest.TestCase):
    def unexpected(
        self, test: str, reason: str, platform: str, *, symlinks: bool = True
    ) -> list[tuple[str, str]]:
        return unexpected_skips([(test, reason)], symlinks=symlinks, platform=platform)

    def test_platform_skip_is_expected_where_listed(self) -> None:
        reason = "junctions exist only on Windows"
        self.assertEqual(self.unexpected(JUNCTION, reason, "linux"), [])
        self.assertEqual(self.unexpected(JUNCTION, reason, "darwin"), [])
        self.assertEqual(
            self.unexpected(EXECUTE, "Windows has no execute permission bit", "win32"),
            [],
        )

    def test_platform_skip_is_unexpected_elsewhere(self) -> None:
        reason = "junctions exist only on Windows"
        self.assertEqual(
            self.unexpected(JUNCTION, reason, "win32"), [(JUNCTION, reason)]
        )

    def test_other_reason_is_unexpected(self) -> None:
        self.assertEqual(
            self.unexpected(JUNCTION, "junctions", "linux"), [(JUNCTION, "junctions")]
        )

    def test_missing_git_is_unexpected(self) -> None:
        self.assertEqual(
            self.unexpected(JUNCTION, "Git is not installed", "linux"),
            [(JUNCTION, "Git is not installed")],
        )

    def test_unlisted_test_is_unexpected(self) -> None:
        self.assertEqual(
            self.unexpected("tests.test_other.Test.test_x", "reason", "linux"),
            [("tests.test_other.Test.test_x", "reason")],
        )

    def test_symbolic_link_skip_needs_missing_privilege_on_windows(self) -> None:
        reason = SYMLINK_REASON + "[WinError 1314] A required privilege is not held"
        self.assertEqual(self.unexpected(SYMLINK, reason, "win32", symlinks=False), [])
        self.assertEqual(
            self.unexpected(SYMLINK, reason, "win32", symlinks=True),
            [(SYMLINK, reason)],
        )

    def test_symbolic_link_skip_is_unexpected_elsewhere(self) -> None:
        reason = SYMLINK_REASON + "[Errno 13] Permission denied"
        self.assertEqual(
            self.unexpected(SYMLINK, reason, "linux", symlinks=False),
            [(SYMLINK, reason)],
        )

    def test_order_of_skips_is_kept(self) -> None:
        skipped = [
            ("b", "x"),
            (JUNCTION, "junctions exist only on Windows"),
            ("a", "y"),
        ]
        self.assertEqual(
            unexpected_skips(skipped, symlinks=True, platform="linux"),
            [("b", "x"), ("a", "y")],
        )


class CanCreateSymlinksTest(unittest.TestCase):
    def test_probe_leaves_directory_empty(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name).resolve()
            self.assertIsInstance(can_create_symlinks(directory), bool)
            self.assertEqual(list(directory.iterdir()), [])
