# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

from __future__ import annotations

import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from opentlv_workspace import checkouts, verification
from opentlv_workspace.bootstrap import Target
from opentlv_workspace.checkouts import CheckoutState, CheckoutStatus
from opentlv_workspace.git import GitError, query_git
from opentlv_workspace.inventory import Repository
from opentlv_workspace.selection import remove_tree
from opentlv_workspace.verification import (
    READ_ONLY_OPTIONS,
    Check,
    Outcome,
    Verification,
    check_outcome,
    verify,
    verify_checkout,
)
from tests.support import (
    SYSTEM_GIT,
    isolate_git,
    make_checkout,
    run_git,
    snapshot,
    write_text,
)

OPENTLV = Repository("github.com", "OpenTLV", "opentlv", "opentlv")
SSH_URL = "git@github.com:OpenTLV/opentlv.git"
READ_ONLY_COMMANDS = {"rev-parse", "remote", "ls-files", "status"}


def commit(path: Path, text: str) -> str:
    """Change README.md in ``path``, commit it, and return the new SHA."""
    write_text(path / "README.md", text)
    run_git(
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "--quiet",
        "--all",
        f"--message={text.strip()}",
        cwd=path,
    )
    return head(path)


def head(path: Path) -> str:
    return run_git("rev-parse", "HEAD", cwd=path).strip()


def completed(returncode: int, stdout: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], returncode, stdout, "secret output")


class CheckOutcomeTest(unittest.TestCase):
    def test_checks_before_the_failed_one_passed_and_later_ones_did_not_run(
        self,
    ) -> None:
        checks = tuple(Check)
        self.assertEqual(
            [check_outcome(checks, Check.REVISION, check) for check in checks],
            [
                Outcome.PASSED,
                Outcome.PASSED,
                Outcome.FAILED,
                Outcome.NOT_RUN,
                Outcome.NOT_RUN,
            ],
        )

    def test_every_check_passed_without_a_failure(self) -> None:
        checks = tuple(Check)
        self.assertEqual(
            {check_outcome(checks, None, check) for check in checks}, {Outcome.PASSED}
        )

    def test_order_is_the_order_of_the_given_checks(self) -> None:
        checks = (Check.CHECKOUT, Check.REVISION, Check.CLEAN_WORK_TREE)
        self.assertIs(
            check_outcome(checks, Check.CHECKOUT, Check.REVISION), Outcome.NOT_RUN
        )
        self.assertIs(
            check_outcome(checks, Check.CLEAN_WORK_TREE, Check.REVISION),
            Outcome.PASSED,
        )


@unittest.skipIf(SYSTEM_GIT is None, "Git is not installed")
class VerifyCheckoutTest(unittest.TestCase):
    """Fixture: a checkout of ``OPENTLV`` whose single commit is the pin."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        isolate_git(self, self.base)
        assert SYSTEM_GIT is not None
        self.git = SYSTEM_GIT
        self.path = make_checkout(self.base / "opentlv", origin=SSH_URL)
        self.revision = head(self.path)

    def verify(self, revision: str | None = None) -> CheckoutStatus:
        target = Target(OPENTLV, self.path, SSH_URL)
        return verify_checkout(target, revision or self.revision, self.git)

    def assertVerified(self) -> None:
        status = self.verify()
        self.assertIs(status.state, CheckoutState.EXISTING, status.problem)
        self.assertIsNone(status.problem)

    def assertRejected(self, *fragments: str, revision: str | None = None) -> str:
        status = self.verify(revision)
        self.assertIs(status.state, CheckoutState.CONFLICT)
        assert status.problem is not None
        for fragment in fragments:
            self.assertIn(fragment, status.problem)
        self.assertNotIn("secret", status.problem)
        self.assertEqual(
            str(status.diagnostic),
            f"github.com/OpenTLV/opentlv: {self.path}: {status.problem}",
        )
        return status.problem

    def evidence(self, revision: str | None = None) -> Verification:
        target = Target(OPENTLV, self.path, SSH_URL)
        return verify(target, revision or self.revision, self.git)

    def test_clean_checkout_at_the_pinned_commit_is_verified(self) -> None:
        self.assertVerified()

    def test_records_what_a_verified_checkout_holds(self) -> None:
        result = self.evidence()
        self.assertTrue(result.verified)
        self.assertIsNone(result.failed)
        self.assertEqual(result.origin, "github.com/OpenTLV/opentlv")
        self.assertEqual(result.revision, self.revision)
        self.assertEqual({result.outcome(check) for check in Check}, {Outcome.PASSED})
        self.assertEqual(result.status, self.verify())

    def test_records_the_failed_check_and_what_it_observed(self) -> None:
        # Each case: a change to a fresh checkout, the check that fails, and
        # the origin and revision that verification could still observe.
        def missing(path: Path) -> None:
            remove_tree(path)

        def plain_directory(path: Path) -> None:
            remove_tree(path)
            path.mkdir()

        def no_origin(path: Path) -> None:
            run_git("remote", "remove", "origin", cwd=path)

        def other_origin(path: Path) -> None:
            run_git(
                "remote", "set-url", "origin", "git@github.com:Other/x.git", cwd=path
            )

        def other_revision(path: Path) -> None:
            commit(path, "newer\n")

        def hidden(path: Path) -> None:
            run_git("update-index", "--assume-unchanged", "README.md", cwd=path)

        def dirty(path: Path) -> None:
            write_text(path / "untracked.txt", "untracked\n")

        pinned = "pinned"
        cases = {
            "missing": (missing, Check.CHECKOUT, None, None),
            "plain directory": (plain_directory, Check.CHECKOUT, None, None),
            "no origin": (no_origin, Check.ORIGIN, None, None),
            "other origin": (other_origin, Check.ORIGIN, "github.com/Other/x", None),
            "other revision": (
                other_revision,
                Check.REVISION,
                "github.com/OpenTLV/opentlv",
                "head",
            ),
            "hidden": (
                hidden,
                Check.HIDDEN_CHANGES,
                "github.com/OpenTLV/opentlv",
                pinned,
            ),
            "dirty": (
                dirty,
                Check.CLEAN_WORK_TREE,
                "github.com/OpenTLV/opentlv",
                pinned,
            ),
        }
        for name, (change, failed, origin, revision) in cases.items():
            with self.subTest(name):
                self.path = make_checkout(self.base / name, origin=SSH_URL)
                self.revision = head(self.path)
                change(self.path)
                expected = None
                if revision == pinned:
                    expected = self.revision
                elif revision == "head":
                    expected = head(self.path)
                result = self.evidence()
                self.assertFalse(result.verified)
                self.assertIs(result.failed, failed)
                self.assertEqual(result.origin, origin)
                self.assertEqual(result.revision, expected)
                self.assertEqual(result.status, self.verify())
                self.assertIs(result.outcome(failed), Outcome.FAILED)

    def test_checkout_without_a_commit_records_no_revision(self) -> None:
        self.path = make_checkout(self.base / "empty", origin=SSH_URL, commit=False)
        result = self.evidence()
        self.assertIs(result.failed, Check.REVISION)
        self.assertIsNone(result.revision)
        self.assertEqual(result.origin, "github.com/OpenTLV/opentlv")

    def test_git_failure_fails_the_check_that_ran_it(self) -> None:
        def fail_status(
            git: Path, directory: Path, *args: str, options: tuple[str, ...] = ()
        ) -> subprocess.CompletedProcess[str]:
            if args[0] == "status":
                raise GitError("git status did not finish within 30 seconds")
            return query_git(git, directory, *args, options=options)

        with mock.patch.object(verification, "query_git", side_effect=fail_status):
            result = self.evidence()
        self.assertIs(result.failed, Check.CLEAN_WORK_TREE)
        self.assertEqual(result.revision, self.revision)
        self.assertIn("cannot be verified with Git", result.status.problem or "")

    def test_branch_and_detached_head_are_both_verified(self) -> None:
        run_git("checkout", "--quiet", "--detach", self.revision, cwd=self.path)
        self.assertVerified()
        run_git("switch", "--quiet", "--create", "feature", cwd=self.path)
        self.assertVerified()

    def test_ignored_files_are_allowed(self) -> None:
        write_text(self.path / ".git" / "info" / "exclude", "*.log\nbuild/\n")
        write_text(self.path / "ignored.log", "ignored\n")
        (self.path / "build").mkdir()
        write_text(self.path / "build" / "output.txt", "output\n")
        self.assertVerified()

    def test_missing_checkout_is_reported_as_missing(self) -> None:
        self.path = self.base / "missing"
        status = self.verify()
        self.assertIs(status.state, CheckoutState.MISSING)

    def test_wrong_origin_is_rejected_before_any_other_check(self) -> None:
        run_git(
            "remote",
            "set-url",
            "origin",
            "git@github.com:Other/opentlv.git",
            cwd=self.path,
        )
        write_text(self.path / "untracked.txt", "untracked\n")
        problem = self.assertRejected(
            "identifies github.com/Other/opentlv, not github.com/OpenTLV/opentlv"
        )
        self.assertNotIn("uncommitted", problem)

    def test_origin_rewritten_by_configuration_is_checked_as_rewritten(self) -> None:
        run_git(
            "config",
            "url.git@github.com:Other/.insteadOf",
            "git@github.com:OpenTLV/",
            cwd=self.path,
        )
        self.assertRejected("identifies github.com/Other/opentlv")

    def test_missing_origin_is_rejected(self) -> None:
        run_git("remote", "remove", "origin", cwd=self.path)
        self.assertRejected("without the remote 'origin'")

    def test_other_revision_is_rejected(self) -> None:
        newer = commit(self.path, "newer\n")
        self.assertRejected(
            f"is at {newer}, not at the pinned commit {self.revision}",
            "never moves a checkout",
        )

    def test_revision_is_compared_in_full(self) -> None:
        self.assertRejected("not at the pinned commit", revision=self.revision[:12])
        self.assertRejected("not at the pinned commit", revision=self.revision.upper())

    def test_checkout_without_a_commit_is_rejected(self) -> None:
        empty = make_checkout(self.base / "empty", origin=SSH_URL, commit=False)
        self.path = empty
        self.assertRejected("has no commit checked out", "git rev-parse failed")

    def test_uncommitted_changes_are_rejected(self) -> None:
        def unstaged() -> None:
            write_text(self.path / "README.md", "unstaged\n")

        def staged() -> None:
            write_text(self.path / "staged.txt", "staged\n")
            run_git("add", "staged.txt", cwd=self.path)

        def deleted() -> None:
            (self.path / "README.md").unlink()

        def untracked() -> None:
            write_text(self.path / "untracked.txt", "untracked\n")

        def untracked_directory() -> None:
            (self.path / "new" / "deep").mkdir(parents=True)
            write_text(self.path / "new" / "deep" / "file.txt", "untracked\n")

        def hidden_by_configuration() -> None:
            run_git("config", "status.showUntrackedFiles", "no", cwd=self.path)
            run_git("config", "status.branch", "true", cwd=self.path)
            write_text(self.path / "untracked.txt", "untracked\n")

        cases = {
            "unstaged": (unstaged, "1 changed tracked path", "README.md"),
            "staged": (staged, "1 changed tracked path", "staged.txt"),
            "deleted": (deleted, "1 changed tracked path", "README.md"),
            "untracked": (untracked, "1 untracked path", "untracked.txt"),
            "untracked directory": (
                untracked_directory,
                "1 untracked path",
                "new/deep/file.txt",
            ),
            "configuration": (
                hidden_by_configuration,
                "has uncommitted changes: 1 untracked path,",
                "untracked.txt",
            ),
        }
        for name, (change, *fragments) in cases.items():
            with self.subTest(name):
                self.path = make_checkout(self.base / name, origin=SSH_URL)
                self.revision = head(self.path)
                change()
                self.assertRejected("has uncommitted changes", *fragments)

    def test_counts_changed_and_untracked_paths(self) -> None:
        write_text(self.path / "README.md", "unstaged\n")
        write_text(self.path / "one.txt", "untracked\n")
        write_text(self.path / " two words.txt", "untracked\n")
        self.assertRejected("1 changed tracked path and 2 untracked paths")

    def test_paths_hidden_from_git_status_are_rejected(self) -> None:
        for flag in ("--assume-unchanged", "--skip-worktree"):
            with self.subTest(flag):
                self.path = make_checkout(self.base / flag.strip("-"), origin=SSH_URL)
                self.revision = head(self.path)
                run_git("update-index", flag, "README.md", cwd=self.path)
                write_text(self.path / "README.md", "hidden change\n")
                self.assertEqual(run_git("status", "--porcelain", cwd=self.path), "")
                self.assertRejected(
                    "1 tracked path marked assume-unchanged or skip-worktree",
                    "'README.md'",
                )

    def test_replace_objects_do_not_hide_changes(self) -> None:
        # A replace ref makes Git read another commit, and its tree, in
        # place of the pin. The work tree matches the replacement, so
        # plain git status reports nothing.
        other = commit(self.path, "replacement\n")
        run_git("checkout", "--quiet", "--detach", self.revision, cwd=self.path)
        write_text(self.path / "README.md", "replacement\n")
        run_git("add", "README.md", cwd=self.path)
        run_git("replace", self.revision, other, cwd=self.path)
        self.assertEqual(run_git("status", "--porcelain", cwd=self.path), "")
        self.assertRejected("1 changed tracked path", "'README.md'")

    def test_file_system_monitor_does_not_run(self) -> None:
        marker = self.base / "monitor-ran"
        monitor = self.base / "monitor"
        write_text(monitor, f'#!/bin/sh\necho ran > "{marker.as_posix()}"\n')
        monitor.chmod(0o755)
        run_git("config", "core.fsmonitor", monitor.as_posix(), cwd=self.path)
        # The monitor runs for an ordinary git status, so the fixture would
        # detect it.
        run_git("status", "--porcelain", cwd=self.path)
        self.assertTrue(marker.exists())
        marker.unlink()
        self.assertVerified()
        self.assertFalse(marker.exists())

    def test_verification_is_read_only(self) -> None:
        # A tracked file whose time stamp differs from the index, and is
        # older than the index, so that Git does not treat it as racy: an
        # ordinary git status would refresh and rewrite the index.
        write_text(self.path / "untracked.txt", "untracked\n")
        past = time.time() - 3600
        os.utime(self.path / "README.md", (past, past))
        before = snapshot(self.base)
        calls: list[tuple[tuple[str, ...], tuple[str, ...]]] = []

        def record(
            git: Path, directory: Path, *args: str, options: tuple[str, ...] = ()
        ) -> subprocess.CompletedProcess[str]:
            calls.append((args, tuple(options)))
            return query_git(git, directory, *args, options=options)

        with (
            mock.patch.object(checkouts, "query_git", side_effect=record),
            mock.patch.object(verification, "query_git", side_effect=record),
        ):
            self.assertRejected("1 untracked path")
        self.assertEqual(snapshot(self.base), before)
        names = [args[0] for args, _ in calls]
        self.assertEqual(set(names), READ_ONLY_COMMANDS)
        for args, options in calls:
            if args[0] in ("ls-files", "status"):
                self.assertEqual(options, READ_ONLY_OPTIONS)
        status_args = next(args for args, _ in calls if args[0] == "status")
        self.assertIn("--untracked-files=all", status_args)
        self.assertIn("--ignore-submodules=none", status_args)

    def test_git_failures_fail_closed(self) -> None:
        cases = {
            "rev-parse output": (
                "rev-parse",
                completed(0, "not-a-sha\n"),
                "git rev-parse printed unexpected output",
            ),
            "ls-files status": (
                "ls-files",
                completed(128),
                "git ls-files failed with exit status 128",
            ),
            "ls-files output": (
                "ls-files",
                completed(0, "garbage\0"),
                "git ls-files printed unexpected output",
            ),
            "status": (
                "status",
                completed(128),
                "git status failed with exit status 128",
            ),
            "status output": (
                "status",
                completed(0, " M README.md\0garbage\0"),
                "git status printed unexpected output",
            ),
            "status code": (
                "status",
                completed(0, "XY README.md\0"),
                "git status printed unexpected output",
            ),
            "status without path": (
                "status",
                completed(0, "?? \0"),
                "git status printed unexpected output",
            ),
            "status of an unchanged path": (
                "status",
                completed(0, "   README.md\0"),
                "git status printed unexpected output",
            ),
            "timeout": (
                "status",
                GitError("git status did not finish within 30 seconds"),
                "cannot be verified with Git: git status did not finish",
            ),
        }
        for name, (command, outcome, fragment) in cases.items():
            with self.subTest(name):

                def fake(
                    git: Path,
                    directory: Path,
                    *args: str,
                    options: tuple[str, ...] = (),
                    command: str = command,
                    outcome: object = outcome,
                ) -> subprocess.CompletedProcess[str]:
                    if args[0] == command:
                        if isinstance(outcome, BaseException):
                            raise outcome
                        assert isinstance(outcome, subprocess.CompletedProcess)
                        return outcome
                    return query_git(git, directory, *args, options=options)

                with mock.patch.object(verification, "query_git", side_effect=fake):
                    self.assertRejected(fragment)


if __name__ == "__main__":
    unittest.main()
