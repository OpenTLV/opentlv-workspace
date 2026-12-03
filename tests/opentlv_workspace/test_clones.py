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

from opentlv_workspace import clones, git
from opentlv_workspace.bootstrap import Plan, Target, plan_bootstrap
from opentlv_workspace.checkouts import CheckoutState, inspect_checkouts
from opentlv_workspace.clones import (
    CloneResult,
    CloneState,
    clone_missing,
    clone_repository,
)
from opentlv_workspace.git import Git, clone_git
from opentlv_workspace.inventory import Repository
from opentlv_workspace.remotes import Transport, remote_url
from tests.support import (
    SYSTEM_GIT,
    hermetic_git_environment,
    make_checkout,
    make_host,
    run_git,
    snapshot,
    write_text,
)

OPENTLV = Repository("github.com", "OpenTLV", "opentlv", "opentlv")
GITHUB = Repository("github.com", "OpenTLV", ".github", ".github")
MISSING = Repository("github.com", "OpenTLV", "missing", "missing")

# Serves "git@<host>:<path>" from bare repositories under a local directory,
# so SSH remotes clone without network access. Git runs it as
# <command> <host> "git-upload-pack '<path>'".
FAKE_SSH = """\
import shlex
import subprocess
import sys
from pathlib import Path

git, root = sys.argv[1], Path(sys.argv[2])
program, path = shlex.split(sys.argv[-1])
service = program.removeprefix("git-")
sys.exit(subprocess.run([git, service, str(root / path)]).returncode)
"""


@unittest.skipIf(SYSTEM_GIT is None, "Git is not installed")
class CloneTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        assert SYSTEM_GIT is not None
        self.git = SYSTEM_GIT
        self.remotes = self.base / "remotes"
        self.parent = self.base / "parent"
        self.parent.mkdir()
        script = self.base / "fake_ssh.py"
        write_text(script, FAKE_SSH)
        environment = hermetic_git_environment(self.base)
        environment["GIT_SSH_COMMAND"] = " ".join(
            f'"{Path(item).as_posix()}"'
            for item in (sys.executable, script, self.git, self.remotes)
        )
        environment["GIT_SSH_VARIANT"] = "simple"
        patcher = mock.patch.dict(os.environ, environment)
        patcher.start()
        self.addCleanup(patcher.stop)
        for repository in (OPENTLV, GITHUB):
            self.make_remote(repository)

    def make_remote(self, repository: Repository) -> Path:
        source = make_checkout(self.base / "sources" / repository.name)
        bare = self.remotes / repository.owner / f"{repository.name}.git"
        bare.parent.mkdir(parents=True, exist_ok=True)
        run_git("clone", "--quiet", "--bare", str(source), str(bare), cwd=self.base)
        return bare

    def target(
        self, repository: Repository = OPENTLV, transport: Transport = Transport.SSH
    ) -> Target:
        return Target(
            repository,
            self.parent / repository.directory,
            remote_url(repository, transport),
        )

    def clone(self, target: Target | None = None) -> CloneResult:
        return clone_repository(target or self.target(), self.git)

    def assertFailed(self, result: CloneResult, *fragments: str) -> str:
        self.assertIs(result.state, CloneState.FAILED, result)
        assert result.problem is not None
        for fragment in fragments:
            self.assertIn(fragment, result.problem)
        return result.problem

    def plan(self, *targets: Target) -> Plan:
        return Plan(
            self.base / "host",
            self.parent,
            Transport.SSH,
            Git(self.git, "test"),
            targets,
        )

    def test_clones_missing_repository(self) -> None:
        target = self.target()
        result = self.clone(target)
        self.assertEqual(result, CloneResult(target, CloneState.CLONED))
        self.assertIsNone(result.diagnostic)
        self.assertEqual(
            (target.path / "README.md").read_text(encoding="utf-8"), "fixture\n"
        )
        self.assertEqual(
            run_git("remote", "get-url", "origin", cwd=target.path).strip(),
            "git@github.com:OpenTLV/opentlv.git",
        )
        self.assertEqual(
            run_git("rev-parse", "--show-toplevel", cwd=target.path).strip(),
            target.path.as_posix(),
        )

    def test_remote_is_named_origin_whatever_the_configuration(self) -> None:
        run_git(
            "config", "--global", "clone.defaultRemoteName", "upstream", cwd=self.base
        )
        target = self.target()
        self.assertIs(self.clone(target).state, CloneState.CLONED)
        self.assertEqual(run_git("remote", cwd=target.path).split(), ["origin"])

    def test_repository_environment_is_ignored(self) -> None:
        other = make_checkout(self.base / "other")
        before = snapshot(other)
        with mock.patch.dict(
            os.environ,
            {"GIT_DIR": str(other / ".git"), "GIT_WORK_TREE": str(other)},
        ):
            result = self.clone()
        self.assertIs(result.state, CloneState.CLONED, result)
        self.assertTrue((self.target().path / ".git").is_dir())
        self.assertEqual(snapshot(other), before)

    def test_runs_clone_from_argument_vector_without_shell(self) -> None:
        target = self.target()
        with mock.patch.object(git.subprocess, "run", wraps=subprocess.run) as spy:
            self.assertIs(self.clone(target).state, CloneState.CLONED)
        command = spy.call_args_list[0].args[0]
        self.assertEqual(
            command,
            [
                str(self.git),
                "clone",
                "--quiet",
                "--origin",
                "origin",
                "--",
                target.url,
                str(target.path),
            ],
        )
        for call in spy.call_args_list:
            self.assertIsInstance(call.args[0], list)
            self.assertFalse(call.kwargs.get("shell", False))
            self.assertIs(call.kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(spy.call_args_list[0].kwargs["cwd"], self.parent)

    def test_option_like_url_is_not_read_as_an_option(self) -> None:
        marker = self.base / "marker"
        target = Target(
            OPENTLV, self.parent / "opentlv", f"--upload-pack=touch {marker}"
        )
        self.assertFailed(self.clone(target), "git clone failed with exit status")
        self.assertFalse(marker.exists())
        self.assertFalse(target.path.exists())

    def test_relative_destination_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            clone_git(self.git, self.target().url, Path("opentlv"))

    def test_existing_path_is_not_cloned_or_changed(self) -> None:
        cases = {
            "file": lambda path: write_text(path, "keep me\n"),
            "empty directory": lambda path: path.mkdir(),
            "directory": lambda path: (
                path.mkdir(),
                write_text(path / "notes.txt", "keep me\n"),
            ),
        }
        target = self.target()
        for name, create in cases.items():
            with self.subTest(name):
                create(target.path)
                before = snapshot(self.parent)
                with mock.patch.object(clones, "clone_git") as clone:
                    problem = self.assertFailed(
                        self.clone(target), "appeared after it was inspected"
                    )
                clone.assert_not_called()
                self.assertNotIn("move it aside", problem)
                self.assertEqual(snapshot(self.parent), before)
                if target.path.is_dir():
                    for item in target.path.iterdir():
                        item.unlink()
                    target.path.rmdir()
                else:
                    target.path.unlink()

    def test_git_refuses_to_overwrite_a_directory_that_appears(self) -> None:
        # The path appears after the existence check, just before Git runs.
        target = self.target()
        target.path.mkdir()
        write_text(target.path / "notes.txt", "keep me\n")
        before = snapshot(self.parent)
        result = clone_git(self.git, target.url, target.path)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(snapshot(self.parent), before)

    def test_failed_clone_is_reported_without_git_output(self) -> None:
        target = self.target(MISSING)
        problem = self.assertFailed(
            self.clone(target),
            "cannot be cloned: git clone failed with exit status",
            "nothing was created at the path",
        )
        self.assertNotIn("fatal", problem)
        self.assertNotIn(str(self.remotes), problem)
        self.assertFalse(target.path.exists())
        diagnostic = self.clone(target).diagnostic
        assert diagnostic is not None
        self.assertEqual(diagnostic.source, "github.com/OpenTLV/missing")
        self.assertEqual(diagnostic.location, str(target.path))

    def test_partial_data_is_left_in_place(self) -> None:
        target = self.target()

        def partial_clone(
            executable: Path, url: str, destination: Path
        ) -> subprocess.CompletedProcess[str]:
            (destination / ".git").mkdir(parents=True)
            write_text(destination / "partial.txt", "partial\n")
            return subprocess.CompletedProcess(
                [], 128, "", "fatal: https://user:secret@example.com/x"
            )

        with mock.patch.object(clones, "clone_git", side_effect=partial_clone):
            problem = self.assertFailed(
                self.clone(target),
                "git clone failed with exit status 128",
                "Git left data at the path",
                "left in place for inspection",
                "move it aside",
            )
        self.assertNotIn("secret", problem)
        self.assertEqual(
            (target.path / "partial.txt").read_text(encoding="utf-8"), "partial\n"
        )
        self.assertTrue((target.path / ".git").is_dir())

    def test_git_that_cannot_run(self) -> None:
        result = clone_repository(self.target(), self.base / "missing-git")
        self.assertFailed(result, "cannot be cloned: cannot run", "nothing was created")
        self.assertFalse(self.target().path.exists())

    def test_clone_that_fails_verification_is_left_in_place(self) -> None:
        # The HTTPS URL is rewritten to a local path, which is not an
        # identity, so the clone succeeds but does not pass inspection.
        run_git(
            "config",
            "--global",
            f"url.{self.remotes.as_posix()}/.insteadOf",
            "https://github.com/",
            cwd=self.base,
        )
        target = self.target(transport=Transport.HTTPS)
        problem = self.assertFailed(
            self.clone(target),
            "was cloned but failed verification",
            "does not identify a repository",
            "left in place",
        )
        self.assertNotIn(str(self.remotes), problem)
        self.assertEqual(
            (target.path / "README.md").read_text(encoding="utf-8"), "fixture\n"
        )

    def test_clone_missing_touches_only_missing_targets(self) -> None:
        existing = self.target(GITHUB)
        make_checkout(existing.path, origin=existing.url)
        write_text(existing.path / "README.md", "uncommitted change\n")
        conflict = Target(
            Repository("github.com", "OpenTLV", "conflict", "conflict"),
            self.parent / "conflict",
            "unused",
        )
        write_text(conflict.path, "not a checkout\n")
        failing = self.target(MISSING)
        cloned = self.target()
        plan = self.plan(existing, conflict, failing, cloned)
        statuses = inspect_checkouts(plan)
        self.assertEqual(
            [status.state for status in statuses],
            [
                CheckoutState.EXISTING,
                CheckoutState.CONFLICT,
                CheckoutState.MISSING,
                CheckoutState.MISSING,
            ],
        )
        before = {
            path: snapshot(path) if path.is_dir() else path.read_bytes()
            for path in (existing.path, conflict.path)
        }

        results = clone_missing(plan, statuses)

        self.assertEqual(
            [(result.target, result.state) for result in results],
            [(failing, CloneState.FAILED), (cloned, CloneState.CLONED)],
        )
        self.assertEqual(snapshot(existing.path), before[existing.path])
        self.assertEqual(conflict.path.read_bytes(), before[conflict.path])

    def test_bootstrap_plan_clones_every_missing_sibling(self) -> None:
        root = make_host(self.parent)
        plan = plan_bootstrap(root, Transport.SSH, git=self.git)
        results = clone_missing(plan, inspect_checkouts(plan))
        self.assertEqual(
            [(result.target.repository.identity, result.state) for result in results],
            [
                ("github.com/OpenTLV/.github", CloneState.CLONED),
                ("github.com/OpenTLV/opentlv", CloneState.CLONED),
            ],
        )
        again = inspect_checkouts(plan)
        self.assertEqual(
            [status.state for status in again],
            [CheckoutState.EXISTING, CheckoutState.EXISTING],
        )
        self.assertEqual(clone_missing(plan, again), ())


if __name__ == "__main__":
    unittest.main()
