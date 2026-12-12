# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Run scripts/run_core_smoke.py as a contributor or CI job would."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests.support import (
    REPOSITORY_ROOT,
    SYSTEM_GIT,
    isolate_git,
    make_fake_cmake,
    make_pinned_workspace,
    smoke_report_violations,
    snapshot,
    write_text,
)

SCRIPT = REPOSITORY_ROOT / "scripts" / "run_core_smoke.py"


@unittest.skipIf(SYSTEM_GIT is None, "Git is not installed")
class RunCoreSmokeScriptTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        isolate_git(self, self.base, remotes=self.base / "remotes")
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        for key in [key for key in os.environ if key.upper().startswith("FAKE_SMOKE_")]:
            del os.environ[key]
        self.workspace = make_pinned_workspace(self.base)
        self.host = self.workspace.host
        self.cmake = make_fake_cmake(self.base / "tools")
        self.output = self.base / "output"
        # Every temporary directory of the script is created here, so the
        # tests can see that it is removed.
        self.temporary = self.base / "temporary"
        self.temporary.mkdir()

    def run_script(self, *args: str) -> subprocess.CompletedProcess[str]:
        environment = dict(os.environ)
        for key in ("TMPDIR", "TEMP", "TMP"):
            environment[key] = str(self.temporary)
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), *args],
            cwd=self.base,
            env=environment,
            capture_output=True,
            encoding="utf-8",
            check=False,
        )

    def smoke(
        self, scenario: str, *args: str
    ) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
        """Run ``scenario`` and return the result and the checked report."""
        result = self.run_script(
            scenario,
            "--root",
            str(self.host),
            "--transport",
            "ssh",
            "--output",
            str(self.output),
            *args,
        )
        data = (self.output / "report.json").read_bytes()
        self.assertTrue(data.endswith(b"\n"))
        self.assertNotIn(b"\r", data)
        text = data.decode("utf-8")
        report = json.loads(text)
        self.assertEqual(smoke_report_violations(report), [])
        self.assertNotIn(self.base.name, text)
        self.assertEqual(os.listdir(self.temporary), [])
        return result, report

    def test_passing_existing_smoke_exits_zero(self) -> None:
        self.workspace.init_submodules()
        before = snapshot(self.workspace.parent)
        result, report = self.smoke("existing", "--cmake", str(self.cmake))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual(snapshot(self.workspace.parent), before)
        self.assertEqual(report["status"], "passed")
        self.assertIn("CMake: ", result.stdout)
        self.assertIn("C++ compiler: Fake++ 2.0", result.stdout)
        self.assertIn("  examples-output: passed (exit status 0)", result.stdout)
        self.assertIn(f"Report: {self.output / 'report.json'}", result.stdout)
        self.assertTrue(result.stdout.endswith("Core smoke passed.\n"))
        for name in ("configure", "examples-output"):
            log = (self.output / "logs" / f"{name}.log").read_text("utf-8")
            self.assertNotIn(self.base.name, log)

    def test_passing_remote_smoke_exits_zero(self) -> None:
        result, report = self.smoke("remote", "--cmake", str(self.cmake))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(report["scenario"], "remote")
        self.assertIn(", removed", result.stdout)

    def test_missing_cmake_exits_three_without_runtime_coverage(self) -> None:
        self.workspace.init_submodules()
        # Git is passed explicitly, and PATH holds no CMake.
        empty = self.base / "empty"
        empty.mkdir()
        os.environ["PATH"] = str(empty)
        result, report = self.smoke("existing", "--git", str(SYSTEM_GIT))
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertEqual(report["status"], "unavailable")
        self.assertRegex(result.stderr, r"error: cmake: cmake(\.exe)? not found")
        self.assertIn("Core smoke unavailable", result.stderr)

    def test_failed_step_exits_one_and_prints_the_log(self) -> None:
        self.workspace.init_submodules()
        os.environ["FAKE_SMOKE_FAIL"] = "install"
        result, report = self.smoke("existing", "--cmake", str(self.cmake))
        self.assertEqual(result.returncode, 1)
        self.assertEqual(report["status"], "failed")
        self.assertIn(
            "error: core smoke: install: cmake failed with exit status 2; see "
            "logs/install.log",
            result.stderr,
        )
        self.assertIn("Last lines of ", result.stderr)
        self.assertIn("  fake install failure", result.stderr)
        self.assertIn("  examples-configure: not-run", result.stdout)

    def test_uninitialized_core_submodule_exits_one(self) -> None:
        result, report = self.smoke("existing", "--cmake", str(self.cmake))
        self.assertEqual(result.returncode, 1)
        self.assertEqual(report["repository"]["status"], "failed")
        self.assertIn("is not initialized; the existing scenario", result.stderr)

    def test_report_that_cannot_be_written_exits_one(self) -> None:
        self.workspace.init_submodules()
        self.output.mkdir()
        (self.output / "report.json").mkdir()
        result = self.run_script(
            "existing",
            "--root",
            str(self.host),
            "--output",
            str(self.output),
            "--cmake",
            str(self.cmake),
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("the report cannot be written", result.stderr)

    def test_usage_errors_exit_two(self) -> None:
        for args in (("unknown",), ("existing", "--root", str(self.base / "missing"))):
            with self.subTest(args=args):
                result = self.run_script(*args)
                self.assertEqual(result.returncode, 2)
                self.assertFalse(self.output.exists())

    def test_default_output_is_ignored_by_the_host(self) -> None:
        self.workspace.init_submodules()
        write_text(self.base / "unused.txt", "x\n")
        result = self.run_script(
            "existing", "--root", str(self.host), "--cmake", str(self.cmake)
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        report = self.host / "build" / "integration" / "core-smoke" / "existing"
        self.assertTrue((report / "report.json").is_file())
        self.assertTrue((report / "logs" / "configure.log").is_file())


if __name__ == "__main__":
    unittest.main()
