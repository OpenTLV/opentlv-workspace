# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from opentlv_workspace import selection
from opentlv_workspace.pinned_siblings import (
    EXISTING_PATH,
    NOT_CHECKED_OUT,
    checkout_pinned_siblings,
)
from opentlv_workspace.remotes import Transport
from opentlv_workspace.selection import plan_integration, select_siblings
from tests.support import (
    SYSTEM_GIT,
    VALID_ENTRIES,
    commit_all,
    isolate_git,
    make_checkout,
    make_pinned_workspace,
    manifest_text,
    run_git,
    snapshot,
    write_text,
)

UNKNOWN_COMMIT = "3" * 40


@unittest.skipIf(SYSTEM_GIT is None, "Git is not installed")
class CheckoutPinnedSiblingsTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        isolate_git(self, self.base, remotes=self.base / "remotes")
        self.workspace = make_pinned_workspace(self.base)
        self.parent = self.workspace.parent

    def plan(self) -> selection.IntegrationPlan:
        return plan_integration(self.workspace.host, Transport.SSH)

    def test_checks_out_every_pinned_commit_as_a_verified_sibling(self) -> None:
        result = checkout_pinned_siblings(self.plan())
        self.assertTrue(result.valid)
        self.assertTrue(result.created)
        self.assertEqual(
            [checkout.path for checkout in result.checkouts],
            [self.parent / item["directory"] for item in VALID_ENTRIES],
        )
        for item, checkout in zip(VALID_ENTRIES, result.checkouts, strict=True):
            with self.subTest(item["name"]):
                self.assertIsNone(checkout.problem)
                head = run_git("rev-parse", "HEAD", cwd=checkout.path).strip()
                self.assertEqual(head, self.workspace.revisions[item["name"]])
                self.assertEqual(
                    run_git("remote", "get-url", "origin", cwd=checkout.path).strip(),
                    f"git@{item['host']}:{item['owner']}/{item['name']}.git",
                )
        # The sibling scenario accepts the new checkouts as they are.
        siblings = select_siblings(self.plan())
        self.assertTrue(siblings.valid, siblings.diagnostics)

    def test_existing_path_stops_everything_and_changes_nothing(self) -> None:
        existing = make_checkout(self.parent / "opentlv")
        write_text(existing / "untracked.txt", "keep\n")
        before = snapshot(self.parent)
        with mock.patch.object(
            selection, "run_bounded", side_effect=AssertionError("ran Git")
        ):
            result = checkout_pinned_siblings(self.plan())
        self.assertFalse(result.valid)
        self.assertFalse(result.created)
        problems = {
            checkout.path.name: checkout.problem for checkout in result.checkouts
        }
        self.assertEqual(
            problems, {".github": NOT_CHECKED_OUT, "opentlv": EXISTING_PATH}
        )
        self.assertEqual(snapshot(self.parent), before)

    def test_every_existing_path_is_reported(self) -> None:
        write_text(self.parent / ".github", "a file\n")
        (self.parent / "opentlv").mkdir()
        before = snapshot(self.parent)
        result = checkout_pinned_siblings(self.plan())
        self.assertFalse(result.created)
        self.assertEqual(
            [checkout.problem for checkout in result.checkouts],
            [EXISTING_PATH, EXISTING_PATH],
        )
        self.assertEqual(snapshot(self.parent), before)

    def test_path_that_cannot_be_inspected_is_never_used(self) -> None:
        error = PermissionError(13, "Permission denied")
        with (
            mock.patch("os.lstat", side_effect=error),
            mock.patch.object(
                selection, "run_bounded", side_effect=AssertionError("ran Git")
            ),
        ):
            result = checkout_pinned_siblings(self.plan())
        self.assertFalse(result.created)
        self.assertEqual(
            [checkout.problem for checkout in result.checkouts],
            [EXISTING_PATH, EXISTING_PATH],
        )
        self.assertFalse((self.parent / ".github").exists())
        self.assertFalse((self.parent / "opentlv").exists())

    def test_failure_is_kept_and_the_others_continue(self) -> None:
        host = self.workspace.host
        pins = [
            {
                **{key: item[key] for key in ("host", "owner", "name")},
                "revision": (
                    UNKNOWN_COMMIT
                    if item["name"] == ".github"
                    else self.workspace.revisions[item["name"]]
                ),
            }
            for item in VALID_ENTRIES
        ]
        write_text(host / "integration.toml", manifest_text(pins))
        commit_all(host, "Pin an unknown commit")
        result = checkout_pinned_siblings(self.plan())
        self.assertTrue(result.created)
        self.assertFalse(result.valid)
        community, core = result.checkouts
        assert community.problem is not None
        self.assertIn(f"cannot be checked out at {UNKNOWN_COMMIT}", community.problem)
        self.assertIn("git fetch failed", community.problem)
        # Nothing is removed: the failed checkout stays for inspection.
        self.assertTrue((self.parent / ".github" / ".git").is_dir())
        self.assertIsNone(core.problem)
        self.assertEqual(
            run_git("rev-parse", "HEAD", cwd=core.path).strip(),
            self.workspace.revisions["opentlv"],
        )

    def test_leaves_the_host_checkout_and_remotes_unchanged(self) -> None:
        host = snapshot(self.workspace.host)
        remotes = snapshot(self.workspace.remotes)
        result = checkout_pinned_siblings(self.plan())
        self.assertTrue(result.valid)
        self.assertEqual(snapshot(self.workspace.host), host)
        self.assertEqual(snapshot(self.workspace.remotes), remotes)


if __name__ == "__main__":
    unittest.main()
