# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Check that the shared Git fixtures are isolated from the contributor."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.support import (
    FIXTURE_TIMEOUT_SECONDS,
    SYSTEM_GIT,
    git_is_isolated,
    isolate_git,
    make_checkout,
    make_remote,
    run_git,
    write_text,
)

LIVE_REMOTES = (
    "https://github.com/OpenTLV/opentlv.git",
    "git://github.com/OpenTLV/opentlv.git",
    "git@github.com:OpenTLV/opentlv.git",
    "ssh://git@github.com/OpenTLV/opentlv.git",
)


def git(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    """Run Git with ``os.environ``, as the code under test does."""
    assert SYSTEM_GIT is not None
    return subprocess.run(
        [str(SYSTEM_GIT), *args],
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=FIXTURE_TIMEOUT_SECONDS,
        check=False,
    )


@unittest.skipIf(SYSTEM_GIT is None, "Git is not installed")
class IsolateGitTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.fixtures = self.base / "fixtures"
        self.fixtures.mkdir()
        self.marker = self.base / "hook-ran"
        self.contributor = self.contributor_setup()

    def contributor_setup(self) -> dict[str, str]:
        """Simulate a contributor whose Git setup would leak into fixtures."""
        hooks = self.base / "hooks"
        hooks.mkdir()
        hook = hooks / "pre-commit"
        write_text(hook, f'#!/bin/sh\necho ran > "{self.marker.as_posix()}"\n')
        hook.chmod(0o755)
        config = self.base / "contributor.gitconfig"
        write_text(
            config,
            "[user]\n"
            "\tname = Contributor\n"
            '[url "https://example.invalid/"]\n'
            "\tinsteadOf = git@github.com:\n"
            "[credential]\n"
            "\thelper = store\n"
            f"[core]\n\thooksPath = {hooks.as_posix()}\n",
        )
        variables = {
            "GIT_CONFIG_GLOBAL": str(config),
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "core.hooksPath",
            "GIT_CONFIG_VALUE_0": hooks.as_posix(),
            "GIT_CONFIG_PARAMETERS": "'commit.gpgsign'='true'",
            "GIT_ASKPASS": "contributor-askpass",
            "SSH_ASKPASS": "contributor-askpass",
            "GIT_SSH_COMMAND": "contributor-ssh",
            "GIT_TEMPLATE_DIR": str(self.base / "templates"),
            "GIT_ALLOW_PROTOCOL": "https:ssh:git:file",
        }
        patcher = mock.patch.dict(os.environ, variables)
        patcher.start()
        self.addCleanup(patcher.stop)
        return variables

    def test_contributor_variables_are_replaced(self) -> None:
        environment = isolate_git(self, self.fixtures)
        for key, value in self.contributor.items():
            with self.subTest(variable=key):
                self.assertNotEqual(os.environ.get(key), value)
        self.assertEqual({key: os.environ[key] for key in environment}, environment)
        self.assertTrue(git_is_isolated())

    def test_contributor_configuration_is_not_read(self) -> None:
        isolate_git(self, self.fixtures)
        checkout = make_checkout(self.base / "checkout")
        listed = run_git("config", "--list", "--show-scope", cwd=checkout)
        self.assertNotIn("Contributor", listed)
        self.assertNotIn("hookspath", listed.lower())
        self.assertNotIn("credential", listed)
        self.assertNotIn("insteadof", listed.lower())
        self.assertFalse(self.marker.exists(), "a contributor hook ran")

    def test_automatic_maintenance_is_disabled(self) -> None:
        # Detached maintenance after a commit could change `.git` after the
        # fixture returns and make snapshot() comparisons fail.
        isolate_git(self, self.fixtures)
        checkout = make_checkout(self.base / "checkout")
        for key, value in (("maintenance.auto", "false"), ("gc.auto", "0")):
            with self.subTest(key=key):
                self.assertEqual(
                    run_git("config", "--get", key, cwd=checkout).strip(), value
                )

    def test_live_remotes_are_refused_without_network(self) -> None:
        isolate_git(self, self.fixtures)
        for url in LIVE_REMOTES:
            with self.subTest(url=url):
                result = git("ls-remote", "--", url, cwd=self.base)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("not allowed", result.stderr)

    def test_fake_ssh_allows_only_local_ssh_remotes(self) -> None:
        remotes = self.base / "remotes"
        isolate_git(self, self.fixtures, remotes=remotes)
        make_remote(remotes, "OpenTLV", "opentlv")
        served = git("ls-remote", "--", LIVE_REMOTES[2], cwd=self.base)
        self.assertEqual(served.returncode, 0, served.stderr)
        self.assertIn("refs/heads/main", served.stdout)
        for url in LIVE_REMOTES[:2]:
            with self.subTest(url=url):
                result = git("ls-remote", "--", url, cwd=self.base)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("not allowed", result.stderr)

    def test_environment_is_restored_after_the_test(self) -> None:
        before = dict(os.environ)
        inner = unittest.TestCase()
        isolate_git(inner, self.fixtures)
        self.assertTrue(git_is_isolated())
        inner.doCleanups()
        self.assertEqual(dict(os.environ), before)
        self.assertFalse(git_is_isolated())

    def test_fixture_commands_refuse_to_run_without_isolation(self) -> None:
        with self.assertRaisesRegex(AssertionError, "isolate_git"):
            run_git("init", "--quiet", cwd=self.base)
        self.assertFalse((self.base / ".git").exists())

    def test_fixtures_keep_the_working_directory_and_clean_up(self) -> None:
        isolate_git(self, self.fixtures)
        cwd = Path.cwd()
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            # Git marks object files read-only, which must not keep the
            # temporary directory from being removed.
            make_remote(directory / "remotes", "OpenTLV", "opentlv")
            make_checkout(directory / "checkout")
        self.assertFalse(directory.exists())
        self.assertEqual(Path.cwd(), cwd)


if __name__ == "__main__":
    unittest.main()
