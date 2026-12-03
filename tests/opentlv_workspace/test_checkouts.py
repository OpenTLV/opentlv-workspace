# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from opentlv_workspace import checkouts
from opentlv_workspace.bootstrap import Plan, Target
from opentlv_workspace.checkouts import (
    CheckoutState,
    CheckoutStatus,
    count,
    inspect_checkout,
    inspect_checkouts,
)
from opentlv_workspace.git import Git, query_git
from opentlv_workspace.inventory import Repository
from opentlv_workspace.remotes import REDACTED_REMOTE, Transport, parse_remote
from tests.support import (
    SYSTEM_GIT,
    isolate_git,
    make_checkout,
    run_git,
    snapshot,
    write_text,
)

OPENTLV = Repository("github.com", "OpenTLV", "opentlv", "opentlv")
GITHUB = Repository("github.com", "OpenTLV", ".github", ".github")
HTTPS_URL = "https://github.com/OpenTLV/opentlv.git"
READ_ONLY_COMMANDS = {
    ("rev-parse",),
    ("remote",),
    ("remote", "get-url", "origin"),
}


def remote_identity(remote: str) -> str:
    return parse_remote(remote).identity


@unittest.skipIf(SYSTEM_GIT is None, "Git is not installed")
class InspectCheckoutTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        isolate_git(self, base)
        self.parent = base / "parent"
        self.parent.mkdir()
        assert SYSTEM_GIT is not None
        self.git = SYSTEM_GIT

    def target(self, repository: Repository = OPENTLV) -> Target:
        return Target(repository, self.parent / repository.directory, HTTPS_URL)

    def inspect(self, repository: Repository = OPENTLV) -> CheckoutStatus:
        return inspect_checkout(self.target(repository), self.git)

    def assertConflict(self, status: CheckoutStatus, *fragments: str) -> str:
        self.assertIs(status.state, CheckoutState.CONFLICT, status)
        assert status.problem is not None
        for fragment in fragments:
            self.assertIn(fragment, status.problem)
        return status.problem

    def test_missing_path(self) -> None:
        status = self.inspect()
        self.assertEqual(status, CheckoutStatus(self.target(), CheckoutState.MISSING))
        self.assertIsNone(status.diagnostic)
        self.assertEqual(snapshot(self.parent), {})

    def test_valid_checkout_with_equivalent_remote_forms(self) -> None:
        remotes = [
            HTTPS_URL,
            "https://github.com/OpenTLV/opentlv",
            "git@github.com:OpenTLV/opentlv.git",
            "ssh://git@github.com:22/opentlv/OPENTLV.git/",
            "https://token@GitHub.com/OpenTLV/opentlv.git",
        ]
        make_checkout(self.target().path, origin=remotes[0])
        for remote in remotes:
            with self.subTest(remote=remote):
                run_git("remote", "set-url", "origin", remote, cwd=self.target().path)
                status = self.inspect()
                self.assertIs(status.state, CheckoutState.EXISTING, status)
                self.assertIsNone(status.problem)
                self.assertTrue(status.work_tree)
                self.assertEqual(status.origin, remote_identity(remote))

    def test_records_the_work_tree_and_the_origin_that_was_found(self) -> None:
        # The origin is recorded as the identity that it reduces to, without
        # the URL or its credentials, also if it identifies another
        # repository.
        path = self.target().path
        self.assertEqual(
            (self.inspect().work_tree, self.inspect().origin), (False, None)
        )
        path.mkdir()
        self.assertEqual(
            (self.inspect().work_tree, self.inspect().origin), (False, None)
        )
        make_checkout(path)
        self.assertEqual(
            (self.inspect().work_tree, self.inspect().origin), (True, None)
        )
        run_git(
            "remote",
            "add",
            "origin",
            "https://secret@github.com/Other/opentlv.git",
            cwd=path,
        )
        status = self.inspect()
        self.assertIs(status.state, CheckoutState.CONFLICT)
        self.assertEqual(
            (status.work_tree, status.origin), (True, "github.com/Other/opentlv")
        )
        run_git("remote", "set-url", "origin", "not a remote", cwd=path)
        self.assertEqual(
            (self.inspect().work_tree, self.inspect().origin), (True, None)
        )

    def test_dirty_checkout_is_valid_and_unchanged(self) -> None:
        path = make_checkout(self.target().path, origin=HTTPS_URL)
        run_git("switch", "--quiet", "--create", "feature", cwd=path)
        write_text(path / "README.md", "modified\n")
        write_text(path / "staged.txt", "staged\n")
        run_git("add", "staged.txt", cwd=path)
        write_text(path / "untracked.txt", "untracked\n")
        status_before = run_git("status", "--porcelain=v1", "--branch", cwd=path)
        before = snapshot(self.parent)

        status = self.inspect()

        self.assertIs(status.state, CheckoutState.EXISTING, status)
        self.assertEqual(snapshot(self.parent), before)
        self.assertEqual(
            run_git("status", "--porcelain=v1", "--branch", cwd=path), status_before
        )
        self.assertIn("## feature", status_before)

    def test_checkout_without_commits_is_valid(self) -> None:
        make_checkout(self.target().path, origin=HTTPS_URL, commit=False)
        self.assertIs(self.inspect().state, CheckoutState.EXISTING)

    def test_linked_work_tree_is_valid(self) -> None:
        main = make_checkout(self.parent / "main", origin=HTTPS_URL)
        path = self.target().path
        run_git("worktree", "add", "--quiet", "-b", "linked", str(path), cwd=main)
        self.assertTrue((path / ".git").is_file())
        before = snapshot(self.parent)
        self.assertIs(self.inspect().state, CheckoutState.EXISTING)
        self.assertEqual(snapshot(self.parent), before)

    def test_other_remotes_do_not_matter(self) -> None:
        path = make_checkout(self.target().path, origin=HTTPS_URL)
        run_git("remote", "add", "fork", "https://github.com/other/opentlv", cwd=path)
        run_git("remote", "add", "local", str(self.parent / "elsewhere"), cwd=path)
        self.assertIs(self.inspect().state, CheckoutState.EXISTING)

    def test_url_rewrite_is_applied_to_origin(self) -> None:
        path = make_checkout(self.target().path, origin="gh:OpenTLV/opentlv")
        run_git("config", "url.https://github.com/.insteadOf", "gh:", cwd=path)
        self.assertIs(self.inspect().state, CheckoutState.EXISTING)

    def test_runs_only_read_only_git_commands(self) -> None:
        path = make_checkout(self.target().path, origin=HTTPS_URL)
        with mock.patch.object(checkouts, "query_git", wraps=query_git) as spy:
            self.assertIs(self.inspect().state, CheckoutState.EXISTING)
        self.assertEqual(spy.call_count, 3)
        for call in spy.call_args_list:
            executable, directory, *args = call.args
            self.assertEqual(executable, self.git)
            self.assertEqual(directory, path)
            command = tuple(arg for arg in args if not arg.startswith("--"))
            self.assertIn(command, READ_ONLY_COMMANDS)

    def test_repository_environment_is_ignored(self) -> None:
        other = make_checkout(self.parent / "other", origin=HTTPS_URL)
        plain = self.parent / "opentlv"
        plain.mkdir()
        with mock.patch.dict(
            os.environ,
            {"GIT_DIR": str(other / ".git"), "GIT_WORK_TREE": str(other)},
        ):
            self.assertConflict(self.inspect(), "is not a Git checkout")

    def test_file_instead_of_directory(self) -> None:
        write_text(self.target().path, "not a checkout\n")
        before = snapshot(self.parent)
        self.assertConflict(self.inspect(), "is not a directory", "move it aside")
        self.assertEqual(snapshot(self.parent), before)

    def test_directory_that_is_not_a_repository(self) -> None:
        plain = self.target().path
        plain.mkdir()
        write_text(plain / "notes.txt", "keep me\n")
        before = snapshot(self.parent)
        status = self.inspect()
        # A temporary directory is normally outside any checkout; if it is
        # inside one, the path is reported as nested instead.
        problem = self.assertConflict(status, "Git checkout", "move it aside")
        self.assertNotIn("fatal", problem)
        self.assertEqual(snapshot(self.parent), before)

    def test_directory_inside_another_checkout(self) -> None:
        make_checkout(self.parent, origin=HTTPS_URL)
        nested = self.target().path
        nested.mkdir()
        write_text(nested / "file.txt", "nested\n")
        before = snapshot(self.parent)
        problem = self.assertConflict(
            self.inspect(), "is a directory inside the Git checkout", "not the root"
        )
        self.assertIn(str(self.parent), problem)
        self.assertEqual(snapshot(self.parent), before)

    def test_bare_repository(self) -> None:
        path = self.target().path
        path.mkdir()
        run_git("init", "--quiet", "--bare", cwd=path)
        run_git("remote", "add", "origin", HTTPS_URL, cwd=path)
        self.assertConflict(self.inspect(), "is a bare repository")

    def test_git_directory(self) -> None:
        # The path is the .git directory of another checkout.
        other = make_checkout(self.parent / "other", origin=HTTPS_URL)
        repository = Repository("github.com", "OpenTLV", "opentlv", ".git")
        target = Target(repository, other / ".git", HTTPS_URL)
        status = inspect_checkout(target, self.git)
        self.assertConflict(status, "is inside a Git directory")

    def test_missing_origin(self) -> None:
        path = make_checkout(self.target().path)
        run_git("remote", "add", "upstream", HTTPS_URL, cwd=path)
        self.assertConflict(
            self.inspect(),
            "without the remote 'origin'",
            f"remote add origin {HTTPS_URL}",
        )

    def test_mismatched_origin(self) -> None:
        make_checkout(
            self.target().path, origin="https://secret@github.com/OpenTLV/other.git"
        )
        problem = self.assertConflict(
            self.inspect(),
            "https://***@github.com/OpenTLV/other.git",
            "identifies github.com/OpenTLV/other, not github.com/OpenTLV/opentlv",
        )
        self.assertNotIn("secret", problem)

    def test_other_host_with_same_path_is_mismatched(self) -> None:
        make_checkout(self.target().path, origin="https://example.com/OpenTLV/opentlv")
        self.assertConflict(self.inspect(), "identifies example.com/OpenTLV/opentlv")

    def test_unsupported_origin_is_redacted(self) -> None:
        remotes = [
            "https://user:secret@github.com/OpenTLV/opentlv.git?token=secret",
            str(self.parent / "secret-local-path"),
            "http://github.com/OpenTLV/opentlv.git",
        ]
        path = make_checkout(self.target().path, origin=remotes[0])
        for remote in remotes:
            with self.subTest(remote=remote):
                run_git("remote", "set-url", "origin", remote, cwd=path)
                problem = self.assertConflict(
                    self.inspect(), REDACTED_REMOTE, "does not identify a repository"
                )
                self.assertNotIn("secret", problem)

    def test_name_that_differs_in_case(self) -> None:
        make_checkout(self.parent / "OpenTLV", origin=HTTPS_URL)
        status = self.inspect()
        if (self.parent / "opentlv").exists():
            # Case-insensitive file system: the alias is reported.
            self.assertConflict(status, "as 'OpenTLV'", "rename it to 'opentlv'")
        else:
            self.assertIs(status.state, CheckoutState.MISSING)

    def test_symbolic_link(self) -> None:
        real = make_checkout(self.parent / "real", origin=HTTPS_URL)
        try:
            self.target().path.symlink_to(real, target_is_directory=True)
        except OSError as error:
            self.skipTest(f"cannot create symbolic links: {error}")
        before = snapshot(self.parent)
        self.assertConflict(self.inspect(), "alias of", str(real))
        self.assertEqual(snapshot(self.parent), before)

    def test_dangling_symbolic_link(self) -> None:
        try:
            self.target().path.symlink_to(
                self.parent / "gone", target_is_directory=True
            )
        except OSError as error:
            self.skipTest(f"cannot create symbolic links: {error}")
        self.assertConflict(self.inspect(), "alias of")

    @unittest.skipUnless(sys.platform == "win32", "junctions exist only on Windows")
    def test_junction(self) -> None:
        real = make_checkout(self.parent / "real", origin=HTTPS_URL)
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(self.target().path), str(real)],
            capture_output=True,
            check=True,
        )
        self.assertConflict(self.inspect(), "alias of", str(real))

    def test_git_error_output_is_not_shown(self) -> None:
        secret = "fatal: https://user:secret@example.com/x from GIT_CONFIG"
        work_tree = subprocess.CompletedProcess([], 0, "false\nfalse\ntrue\n\n", "")
        remotes = subprocess.CompletedProcess([], 0, "origin\n", "")
        failed = subprocess.CompletedProcess([], 128, "", secret)
        cases = {
            "rev-parse": ([failed], "git rev-parse failed with exit status 128"),
            "remote": ([work_tree, failed], "git remote failed with exit status 128"),
            "remote get-url": (
                [work_tree, remotes, failed],
                "git remote get-url failed with exit status 128",
            ),
        }
        self.target().path.mkdir()
        for command, (results, expected) in cases.items():
            with self.subTest(command=command):
                with mock.patch.object(checkouts, "query_git", side_effect=results):
                    problem = self.assertConflict(self.inspect(), expected)
                self.assertNotIn("secret", problem)
                self.assertNotIn("fatal", problem)

    def test_path_that_cannot_be_inspected(self) -> None:
        denied = PermissionError(13, "Permission denied")
        self.target().path.mkdir()
        cases = {
            "lstat": "cannot be inspected: Permission denied",
            "listdir": "cannot list the parent directory: Permission denied",
        }
        for function, expected in cases.items():
            with self.subTest(function=function):
                with (
                    mock.patch.object(checkouts.os, function, side_effect=denied),
                    mock.patch.object(checkouts, "query_git") as query,
                ):
                    self.assertConflict(self.inspect(), expected)
                query.assert_not_called()

    def test_unexpected_rev_parse_output(self) -> None:
        self.target().path.mkdir()
        for output in ("", "true\nfalse\n", "yes\nno\nmaybe\n"):
            with self.subTest(output=output):
                result = subprocess.CompletedProcess([], 0, output, "")
                with mock.patch.object(checkouts, "query_git", return_value=result):
                    self.assertConflict(
                        self.inspect(), "git rev-parse printed unexpected output"
                    )

    def test_git_that_cannot_run(self) -> None:
        make_checkout(self.target().path, origin=HTTPS_URL)
        status = inspect_checkout(self.target(), self.parent / "missing-git")
        self.assertConflict(status, "cannot be inspected with Git")

    def test_diagnostic_names_repository_and_path(self) -> None:
        write_text(self.target().path, "")
        diagnostic = self.inspect().diagnostic
        assert diagnostic is not None
        self.assertEqual(diagnostic.source, "github.com/OpenTLV/opentlv")
        self.assertEqual(diagnostic.location, str(self.target().path))

    def test_inspect_checkouts_keeps_inventory_order(self) -> None:
        make_checkout(
            self.parent / ".github", origin="git@github.com:OpenTLV/.github.git"
        )
        plan = Plan(
            self.parent / "host",
            self.parent,
            Transport.HTTPS,
            Git(self.git, "test"),
            (
                Target(GITHUB, self.parent / ".github", "unused"),
                self.target(),
                Target(
                    Repository("github.com", "OpenTLV", "zz", "zz"),
                    self.parent / "zz",
                    "unused",
                ),
            ),
        )
        write_text(self.parent / "zz", "")
        statuses = inspect_checkouts(plan)
        self.assertEqual(
            [status.state for status in statuses],
            [CheckoutState.EXISTING, CheckoutState.MISSING, CheckoutState.CONFLICT],
        )
        self.assertEqual(count(statuses, CheckoutState.MISSING), 1)


if __name__ == "__main__":
    unittest.main()
