# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Run scripts/run_tests.py on fixture test packages, as CI would."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from tests.support import REPOSITORY_ROOT, SYSTEM_GIT, isolate_git, write_text

SCRIPT = REPOSITORY_ROOT / "scripts" / "run_tests.py"

# A skip that the workspace suite expects on the current platform.
if sys.platform == "win32":
    EXPECTED_TEST = "test_skips_file_without_execute_permission"
    EXPECTED_REASON = "Windows has no execute permission bit"
else:
    EXPECTED_TEST = "test_quoted_path_entry_on_windows"
    EXPECTED_REASON = "PATH quoting is Windows only"
FIXTURE_CLASS = "tests.opentlv_workspace.test_git.FindGitTest"


@unittest.skipIf(SYSTEM_GIT is None, "Git is not installed")
class RunTestsScriptTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.parent = Path(self._tmp.name).resolve()
        isolate_git(self, self.parent)
        self.root = self.parent / "host"
        self.package = self.root / "tests" / "opentlv_workspace"
        self.package.mkdir(parents=True)
        write_text(self.root / "tests" / "__init__.py", "")
        write_text(self.package / "__init__.py", "")

    def fixture(self, body: str) -> None:
        """Write the fixture module ``test_git.py`` with class FindGitTest."""
        source = "import unittest\n\n\nclass FindGitTest(unittest.TestCase):\n"
        write_text(self.package / "test_git.py", source + textwrap.indent(body, "    "))

    def run_script(
        self, *args: str, env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                "-B",
                str(SCRIPT),
                "--start-directory",
                str(self.root / "tests"),
                "--top-level-directory",
                str(self.root),
                *args,
            ],
            cwd=self.parent,
            env=env,
            capture_output=True,
            encoding="utf-8",
            check=False,
        )

    def test_expected_skip_passes_and_reports_versions(self) -> None:
        self.fixture(
            textwrap.dedent(
                f"""\
                def test_passes(self):
                    pass

                @unittest.skip({EXPECTED_REASON!r})
                def {EXPECTED_TEST}(self):
                    pass
                """
            )
        )
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Platform: ", result.stdout)
        self.assertIn("Python: CPython ", result.stdout)
        self.assertIn("Git: ", result.stdout)
        self.assertIn("Symbolic links: ", result.stdout)
        self.assertIn("2 tests ran: 1 passed, 1 skipped as expected.\n", result.stdout)
        self.assertIn(f"{EXPECTED_TEST} ", result.stderr)

    def test_unexpected_skip_fails(self) -> None:
        self.fixture(
            textwrap.dedent(
                """\
                @unittest.skip("Git is not installed")
                def test_needs_git(self):
                    pass
                """
            )
        )
        result = self.run_script()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            f"error: unexpected skip: {FIXTURE_CLASS}.test_needs_git: "
            "Git is not installed\n",
            result.stderr,
        )
        self.assertIn("1 unexpected skip(s)", result.stderr)

    def test_expected_test_with_another_reason_fails(self) -> None:
        self.fixture(
            textwrap.dedent(
                f"""\
                @unittest.skip("another reason")
                def {EXPECTED_TEST}(self):
                    pass
                """
            )
        )
        result = self.run_script()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            f"error: unexpected skip: {FIXTURE_CLASS}.{EXPECTED_TEST}: another reason",
            result.stderr,
        )

    def test_failing_test_fails(self) -> None:
        self.fixture("def test_fails(self):\n    self.fail('broken')\n")
        result = self.run_script()
        self.assertEqual(result.returncode, 1)
        self.assertIn("AssertionError: broken", result.stderr)
        self.assertIn("error: the workspace tests failed\n", result.stderr)

    def test_import_error_fails(self) -> None:
        write_text(self.package / "test_broken.py", "import missing_module\n")
        self.fixture("def test_passes(self):\n    pass\n")
        result = self.run_script()
        self.assertEqual(result.returncode, 1)
        self.assertIn("missing_module", result.stderr)
        self.assertIn("error: the workspace tests failed\n", result.stderr)

    def test_no_tests_fails(self) -> None:
        result = self.run_script()
        self.assertEqual(result.returncode, 1)
        self.assertIn("error: no tests were found\n", result.stderr)

    def test_matching_python_version_passes(self) -> None:
        self.fixture("def test_passes(self):\n    pass\n")
        version = f"{sys.version_info.major}.{sys.version_info.minor}"
        result = self.run_script("--python", version)
        if sys.version_info.releaselevel == "final":
            self.assertEqual(result.returncode, 0, result.stderr)
        else:
            self.assertEqual(result.returncode, 1)
            self.assertIn("expected a final CPython", result.stderr)

    def test_other_python_version_fails(self) -> None:
        self.fixture("def test_passes(self):\n    pass\n")
        other = f"3.{sys.version_info.minor + 1}"
        result = self.run_script("--python", other)
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"error: expected CPython {other}, but this is ", result.stderr)
        self.assertNotIn("Platform: ", result.stdout)

    def test_malformed_python_version_is_a_usage_error(self) -> None:
        result = self.run_script("--python", "3")
        self.assertEqual(result.returncode, 2)
        self.assertIn("--python 3 is not a version like 3.11", result.stderr)

    def test_missing_start_directory_is_a_usage_error(self) -> None:
        result = subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "--start-directory", "missing"],
            cwd=self.parent,
            capture_output=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("--start-directory missing is not a directory", result.stderr)

    def test_missing_git_fails(self) -> None:
        self.fixture("def test_passes(self):\n    pass\n")
        empty = self.parent / "empty"
        empty.mkdir()
        env = dict(os.environ, PATH=str(empty))
        result = self.run_script(env=env)
        self.assertEqual(result.returncode, 1)
        self.assertIn("error: Git is required: ", result.stderr)
        self.assertNotIn("Platform: ", result.stdout)
