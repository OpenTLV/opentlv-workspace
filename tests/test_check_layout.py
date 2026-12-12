# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Run scripts/check_layout.py as a contributor, hook, or CI job would."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.support import (
    REPOSITORY_ROOT,
    SYSTEM_GIT,
    VALID_ENTRIES,
    commit_all,
    copy_scripts,
    gitmodules_text,
    isolate_git,
    make_host,
    run_git,
    set_gitlinks,
    write_text,
)

SCRIPT = REPOSITORY_ROOT / "scripts" / "check_layout.py"
CONSISTENT = "Submodules, Gitlinks, and editor workspace are consistent.\n"
SHA = "0123456789abcdef0123456789abcdef01234567"


def run(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, *args],
        cwd=cwd,
        capture_output=True,
        encoding="utf-8",
        check=False,
    )


@unittest.skipIf(SYSTEM_GIT is None, "Git is not installed")
class CheckLayoutScriptTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        isolate_git(self, self.base)

    def test_repository_checkout_passes_from_another_directory(self) -> None:
        result = run(str(SCRIPT), cwd=self.base)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, CONSISTENT)
        self.assertEqual(result.stderr, "")

    def test_relocated_copy_checks_its_own_checkout(self) -> None:
        root = make_host(self.base / "nested", name="relocated-host")
        script = copy_scripts(root) / "check_layout.py"
        result = run(str(script), cwd=self.base)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, CONSISTENT)

    def test_problems_fail_with_rules_reference(self) -> None:
        text = gitmodules_text(VALID_ENTRIES).replace("ignore = all", "ignore = dirty")
        root = make_host(self.base / "parent", gitmodules=text)
        result = run(str(SCRIPT), "--root", str(root), cwd=self.base)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn(
            "error: .gitmodules: submodule 'repos/opentlv': ignore: is 'dirty'; "
            "every submodule sets ignore = all\n",
            result.stderr,
        )
        self.assertTrue(
            result.stderr.endswith(
                "3 problem(s) found; see docs/layout.md for the rules.\n"
            ),
            result.stderr,
        )

    def test_gitlink_only_change_in_index_is_checked(self) -> None:
        root = make_host(self.base / "parent")
        revision = commit_all(root, "Add submodules")
        set_gitlinks(root, {"repos/extra": SHA})
        result = run(str(SCRIPT), "--root", str(root), cwd=self.base)
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Gitlinks: repos/extra: is a Gitlink without an entry", result.stderr
        )
        # The commit itself is still consistent.
        result = run(
            str(SCRIPT), "--root", str(root), "--revision", revision, cwd=self.base
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_invalid_revision_is_a_usage_error(self) -> None:
        result = run(str(SCRIPT), "--revision", "main", cwd=self.base)
        self.assertEqual(result.returncode, 2)
        self.assertIn(
            "--revision 'main' is a branch, tag, or other Git ref", result.stderr
        )

    def test_root_must_be_a_directory(self) -> None:
        missing = self.base / "missing"
        result = run(str(SCRIPT), "--root", str(missing), cwd=self.base)
        self.assertEqual(result.returncode, 2)
        self.assertIn(f"--root {missing} is not a directory", result.stderr)

    def test_missing_git_fails(self) -> None:
        missing = self.base / "no-git"
        result = run(str(SCRIPT), "--git", str(missing), cwd=self.base)
        self.assertEqual(result.returncode, 1)
        self.assertTrue(result.stderr.startswith("error: git: "), result.stderr)

    def test_workspace_file_is_read_from_the_index_or_the_revision(self) -> None:
        root = make_host(self.base / "parent")
        revision = commit_all(root, "Add submodules")
        write_text(root / "opentlv.code-workspace", '{"folders": []}\n')
        result = run(str(SCRIPT), "--root", str(root), cwd=self.base)
        self.assertEqual(result.returncode, 0, result.stderr)
        run_git("add", "opentlv.code-workspace", cwd=root)
        result = run(str(SCRIPT), "--root", str(root), cwd=self.base)
        self.assertEqual(result.returncode, 1)
        self.assertIn("missing the host root", result.stderr)
        result = run(
            str(SCRIPT), "--root", str(root), "--revision", revision, cwd=self.base
        )
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
