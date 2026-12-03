# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from opentlv_workspace.git import (
    REPOSITORY_ENVIRONMENT,
    GitError,
    clone_git,
    discover_git,
    executable_name,
    find_git,
    git_version,
    parse_version,
    query_git,
    run_bounded,
)
from tests.support import SYSTEM_GIT, make_executable


class ParseVersionTest(unittest.TestCase):
    def test_versions(self) -> None:
        cases = {
            "git version 2.47.1\n": "2.47.1",
            "git version 2.47.1.windows.1\n": "2.47.1.windows.1",
            "git version 2.39.3 (Apple Git-145)\n": "2.39.3",
            "git version 2.43.0\nextra line\n": "2.43.0",
        }
        for output, expected in cases.items():
            with self.subTest(output=output):
                self.assertEqual(parse_version(output), expected)

    def test_not_git(self) -> None:
        for output in ("", "Python 3.11.9", "git version", "git version unknown"):
            with self.subTest(output=output):
                self.assertIsNone(parse_version(output))

    def test_executable_name(self) -> None:
        self.assertEqual(executable_name("win32"), "git.exe")
        self.assertEqual(executable_name("linux"), "git")
        self.assertEqual(executable_name("darwin"), "git")


class FindGitTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()

    def test_searches_path_in_order(self) -> None:
        first = self.tmp / "first"
        second = self.tmp / "second"
        empty = self.tmp / "empty"
        for directory in (first, second, empty):
            directory.mkdir()
        expected = make_executable(second / executable_name())
        make_executable(first / "not-git")
        search_path = os.pathsep.join([str(empty), str(first), str(second)])
        self.assertEqual(find_git(search_path=search_path), expected)

        earlier = make_executable(first / executable_name())
        self.assertEqual(find_git(search_path=search_path), earlier)

    def test_skips_relative_and_empty_entries(self) -> None:
        # The current directory is not searched, even when PATH names it.
        make_executable(self.tmp / executable_name())
        with contextlib.chdir(self.tmp):
            for search_path in ("", os.curdir, os.pathsep, f"{os.curdir}{os.pathsep}"):
                with self.subTest(search_path=search_path):
                    with self.assertRaises(GitError) as context:
                        find_git(search_path=search_path)
                    self.assertIn("not found", str(context.exception))
                    self.assertIn("--git", str(context.exception))

    def test_skips_directory_named_like_git(self) -> None:
        (self.tmp / executable_name()).mkdir()
        with self.assertRaises(GitError):
            find_git(search_path=str(self.tmp))

    @unittest.skipIf(sys.platform == "win32", "Windows has no execute permission bit")
    def test_skips_file_without_execute_permission(self) -> None:
        path = self.tmp / executable_name()
        path.write_text("", encoding="utf-8")
        path.chmod(0o644)
        with self.assertRaises(GitError):
            find_git(search_path=str(self.tmp))

    def test_explicit_path(self) -> None:
        path = make_executable(self.tmp / "custom-git")
        self.assertEqual(find_git(path, search_path=""), path)

    def test_explicit_relative_path_uses_current_directory(self) -> None:
        path = make_executable(self.tmp / "custom-git")
        with contextlib.chdir(self.tmp):
            self.assertEqual(find_git(Path("custom-git")), path)

    @unittest.skipUnless(sys.platform == "win32", "PATH quoting is Windows only")
    def test_quoted_path_entry_on_windows(self) -> None:
        directory = self.tmp / "Program Files" / "Git" / "cmd"
        directory.mkdir(parents=True)
        expected = make_executable(directory / executable_name())
        self.assertEqual(find_git(search_path=f'"{directory}"'), expected)

    @unittest.skipIf(sys.platform == "win32", "Windows strips quotes from PATH")
    def test_quoted_path_entry_is_not_absolute_elsewhere(self) -> None:
        make_executable(self.tmp / executable_name())
        with self.assertRaises(GitError):
            find_git(search_path=f'"{self.tmp}"')

    @unittest.skipIf(sys.platform == "win32", "Windows has no execute permission bit")
    def test_explicit_path_without_execute_permission(self) -> None:
        path = self.tmp / "custom-git"
        path.write_text("", encoding="utf-8")
        path.chmod(0o644)
        with self.assertRaises(GitError) as context:
            find_git(path)
        self.assertIn("is not executable", str(context.exception))

    def test_explicit_path_problems(self) -> None:
        cases = {
            self.tmp / "missing": "does not exist",
            self.tmp: "is a directory",
        }
        for path, fragment in cases.items():
            with self.subTest(path=path):
                with self.assertRaises(GitError) as context:
                    find_git(path)
                self.assertIn(fragment, str(context.exception))


class GitVersionTest(unittest.TestCase):
    def run_with(self, **result: object) -> str:
        completed = subprocess.CompletedProcess(
            ["git", "--version"],
            result.get("returncode", 0),
            stdout=result.get("stdout", ""),
            stderr=result.get("stderr", ""),
        )
        with mock.patch("subprocess.run", return_value=completed) as run:
            version = git_version(Path("git"))
        self.assertEqual(run.call_args.args[0], ["git", "--version"])
        self.assertIs(run.call_args.kwargs["stdin"], subprocess.DEVNULL)
        return version

    def test_version(self) -> None:
        self.assertEqual(self.run_with(stdout="git version 2.47.1\n"), "2.47.1")

    def test_failure_exit_status(self) -> None:
        with self.assertRaises(GitError) as context:
            self.run_with(returncode=3, stderr="fatal: broken\n")
        self.assertIn(
            "failed with exit status 3: fatal: broken", str(context.exception)
        )

    def test_failure_detail_falls_back_to_standard_output(self) -> None:
        cases = {
            "usage: git\n": "failed with exit status 1: usage: git",
            "": "failed with exit status 1",
        }
        for stdout, expected in cases.items():
            with self.subTest(stdout=stdout):
                with self.assertRaises(GitError) as context:
                    self.run_with(returncode=1, stdout=stdout)
                message = str(context.exception)
                self.assertTrue(message.endswith(expected), message)

    def test_unexpected_output(self) -> None:
        with self.assertRaises(GitError) as context:
            self.run_with(stdout="Python 3.11.9\n")
        self.assertIn("does not look like Git", str(context.exception))
        self.assertIn("'Python 3.11.9'", str(context.exception))

    def test_cannot_run(self) -> None:
        error = PermissionError(13, "Permission denied")
        with mock.patch("subprocess.run", side_effect=error):
            with self.assertRaises(GitError) as context:
                git_version(Path("git"))
        self.assertIn("cannot run git: Permission denied", str(context.exception))

    def test_timeout(self) -> None:
        error = subprocess.TimeoutExpired(["git", "--version"], 30)
        with mock.patch("subprocess.run", side_effect=error):
            with self.assertRaises(GitError) as context:
                git_version(Path("git"))
        self.assertIn("did not finish within 30 seconds", str(context.exception))

    def test_other_program_is_rejected(self) -> None:
        # The Python interpreter runs but does not report a Git version.
        with self.assertRaises(GitError) as context:
            discover_git(Path(sys.executable))
        self.assertIn("does not look like Git", str(context.exception))

    @unittest.skipIf(SYSTEM_GIT is None, "Git is not installed")
    def test_system_git(self) -> None:
        assert SYSTEM_GIT is not None
        git = discover_git(search_path=str(SYSTEM_GIT.parent))
        self.assertEqual(git.executable, SYSTEM_GIT)
        self.assertRegex(git.version, r"^\d+\.\d+")


class QueryGitTest(unittest.TestCase):
    def test_runs_in_directory_without_repository_variables(self) -> None:
        completed = subprocess.CompletedProcess([], 0, stdout="out", stderr="")
        variables = {
            "GIT_DIR": "elsewhere/.git",
            "GIT_WORK_TREE": "elsewhere",
            "GIT_CEILING_DIRECTORIES": "elsewhere",
            "GIT_TERMINAL_PROMPT": "0",
        }
        with mock.patch.dict(os.environ, variables):
            with mock.patch("subprocess.run", return_value=completed) as run:
                result = query_git(Path("git"), Path("repo"), "remote")
        self.assertIs(result, completed)
        self.assertEqual(run.call_args.args[0], ["git", "-C", "repo", "remote"])
        kwargs = run.call_args.kwargs
        self.assertIs(kwargs["stdin"], subprocess.DEVNULL)
        self.assertFalse(kwargs.get("shell", False))
        self.assertNotIn("GIT_DIR", kwargs["env"])
        self.assertNotIn("GIT_WORK_TREE", kwargs["env"])
        self.assertNotIn("GIT_CEILING_DIRECTORIES", kwargs["env"])
        self.assertEqual(kwargs["env"]["GIT_TERMINAL_PROMPT"], "0")

    def test_every_repository_variable_is_removed(self) -> None:
        completed = subprocess.CompletedProcess([], 0, stdout="", stderr="")
        kept = {"GIT_SSH_COMMAND": "ssh", "GIT_CONFIG_GLOBAL": "config"}
        variables = {name: "elsewhere" for name in REPOSITORY_ENVIRONMENT}
        destination = Path(os.path.abspath("parent")) / "opentlv"
        calls = {
            "query": lambda: query_git(Path("git"), Path("repo"), "remote"),
            "clone": lambda: clone_git(Path("git"), "url", destination),
            "bounded": lambda: run_bounded(
                Path("git"), Path("repo"), "fetch", timeout=5
            ),
        }
        for name, call in calls.items():
            with self.subTest(name):
                with mock.patch.dict(os.environ, {**variables, **kept}):
                    with mock.patch("subprocess.run", return_value=completed) as run:
                        call()
                env = run.call_args.kwargs["env"]
                self.assertEqual(REPOSITORY_ENVIRONMENT & env.keys(), set())
                for key, value in kept.items():
                    self.assertEqual(env[key], value)

    def test_clone_has_no_time_limit_and_runs_from_the_parent(self) -> None:
        completed = subprocess.CompletedProcess([], 0, stdout="", stderr="")
        destination = Path(os.path.abspath("parent")) / "opentlv"
        with mock.patch("subprocess.run", return_value=completed) as run:
            self.assertIs(clone_git(Path("git"), "url", destination), completed)
        kwargs = run.call_args.kwargs
        self.assertIsNone(kwargs["timeout"])
        self.assertEqual(kwargs["cwd"], destination.parent)
        self.assertIs(kwargs["stdin"], subprocess.DEVNULL)

    def test_failure_exit_status_is_returned(self) -> None:
        completed = subprocess.CompletedProcess([], 128, stdout="", stderr="fatal")
        with mock.patch("subprocess.run", return_value=completed):
            result = query_git(Path("git"), Path("repo"), "rev-parse")
        self.assertEqual(result.returncode, 128)

    def test_cannot_run(self) -> None:
        error = FileNotFoundError(2, "No such file or directory")
        with mock.patch("subprocess.run", side_effect=error):
            with self.assertRaises(GitError) as context:
                query_git(Path("git"), Path("repo"), "remote")
        self.assertIn("cannot run git: No such file", str(context.exception))

    def test_timeout(self) -> None:
        error = subprocess.TimeoutExpired(["git"], 30)
        with mock.patch("subprocess.run", side_effect=error):
            with self.assertRaises(GitError) as context:
                query_git(Path("git"), Path("repo"), "rev-parse")
        self.assertIn(
            "git rev-parse did not finish within 30 seconds", str(context.exception)
        )


class RunBoundedTest(unittest.TestCase):
    def test_runs_in_directory_without_prompt_and_with_time_limit(self) -> None:
        completed = subprocess.CompletedProcess([], 0, stdout="", stderr="")
        variables = {"GIT_DIR": "elsewhere/.git", "GIT_TERMINAL_PROMPT": "1"}
        with mock.patch.dict(os.environ, variables):
            with mock.patch("subprocess.run", return_value=completed) as run:
                result = run_bounded(
                    Path("git"), Path("repo"), "fetch", "origin", timeout=42
                )
        self.assertIs(result, completed)
        self.assertEqual(
            run.call_args.args[0], ["git", "-C", "repo", "fetch", "origin"]
        )
        kwargs = run.call_args.kwargs
        self.assertEqual(kwargs["timeout"], 42)
        self.assertIs(kwargs["stdin"], subprocess.DEVNULL)
        self.assertFalse(kwargs.get("shell", False))
        self.assertNotIn("GIT_DIR", kwargs["env"])
        self.assertEqual(kwargs["env"]["GIT_TERMINAL_PROMPT"], "0")

    def test_failure_exit_status_is_returned(self) -> None:
        completed = subprocess.CompletedProcess([], 128, stdout="", stderr="fatal")
        with mock.patch("subprocess.run", return_value=completed):
            result = run_bounded(Path("git"), Path("repo"), "fetch", timeout=5)
        self.assertEqual(result.returncode, 128)

    def test_timeout(self) -> None:
        error = subprocess.TimeoutExpired(["git"], 600)
        with mock.patch("subprocess.run", side_effect=error):
            with self.assertRaises(GitError) as context:
                run_bounded(Path("git"), Path("repo"), "fetch", timeout=600)
        self.assertIn(
            "git fetch did not finish within 600 seconds", str(context.exception)
        )

    def test_cannot_run(self) -> None:
        error = FileNotFoundError(2, "No such file or directory")
        with mock.patch("subprocess.run", side_effect=error):
            with self.assertRaises(GitError) as context:
                run_bounded(Path("git"), Path("repo"), "init", timeout=5)
        self.assertIn("cannot run git: No such file", str(context.exception))


if __name__ == "__main__":
    unittest.main()
