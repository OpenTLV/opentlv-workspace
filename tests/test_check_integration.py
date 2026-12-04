# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Run scripts/check_integration.py as a contributor or CI job would."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

from tests.support import (
    REPOSITORY_ROOT,
    SYSTEM_GIT,
    commit_all,
    isolate_git,
    make_pinned_workspace,
    run_git,
    snapshot,
    write_text,
)

SCRIPT = REPOSITORY_ROOT / "scripts" / "check_integration.py"


def run(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    # The script inherits the Git isolation of the calling test. -B keeps
    # Python from writing bytecode caches next to the scripts.
    return subprocess.run(
        [sys.executable, "-B", str(SCRIPT), *args],
        cwd=cwd,
        env=dict(os.environ),
        capture_output=True,
        encoding="utf-8",
        check=False,
    )


@unittest.skipIf(SYSTEM_GIT is None, "Git is not installed")
class CheckIntegrationScriptTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        isolate_git(self, self.base, remotes=self.base / "remotes")
        self.workspace = make_pinned_workspace(self.base)
        self.host = self.workspace.host
        self.report = self.base / "reports" / "report.json"

    def check(
        self, scenario: str, *args: str
    ) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
        result = run(
            scenario,
            "--root",
            str(self.host),
            "--transport",
            "ssh",
            "--report",
            str(self.report),
            *args,
            cwd=self.base,
        )
        report = json.loads(self.report.read_text(encoding="utf-8"))
        return result, report

    def test_verified_siblings_exit_zero_with_a_report(self) -> None:
        self.workspace.make_siblings()
        before = snapshot(self.workspace.parent)
        result, report = self.check("sibling")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual(snapshot(self.workspace.parent), before)
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["scenario"], "sibling")
        revision = run_git("rev-parse", "HEAD", cwd=self.host).strip()
        self.assertIn(f"Workspace revision: {revision} (verified)", result.stdout)
        self.assertIn(
            "Checked 2 managed repositories: 2 verified, 0 failed, 0 not checked.",
            result.stdout,
        )
        self.assertIn(f"Report: {self.report}", result.stdout)

    def test_verified_remote_checkouts_exit_zero(self) -> None:
        result, report = self.check("remote")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["scenario"], "remote")
        self.assertEqual(
            [item["actual"]["revision"] for item in report["repositories"]],
            [self.workspace.revisions[".github"], self.workspace.revisions["opentlv"]],
        )
        self.assertIn(", removed", result.stdout)

    def test_failed_checkout_exits_one_with_actionable_evidence(self) -> None:
        paths = self.workspace.make_siblings()
        write_text(paths["opentlv"] / "README.md", "changed\n")
        before = snapshot(self.workspace.parent)
        result, report = self.check("sibling")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(snapshot(self.workspace.parent), before)
        self.assertEqual(report["status"], "failed")
        self.assertIn(
            f"error: github.com/OpenTLV/opentlv: {paths['opentlv']}: has "
            "uncommitted changes",
            result.stderr,
        )
        self.assertIn("1 problem(s) found", result.stderr)
        self.assertIn("1 verified, 1 failed", result.stdout)
        self.assertEqual(report["problems"][0]["source"], "github.com/OpenTLV/opentlv")

    def test_missing_checkouts_are_reported_not_cloned(self) -> None:
        result, report = self.check("sibling")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(
            [item["status"] for item in report["repositories"]], ["failed", "failed"]
        )
        self.assertEqual(
            sorted(os.listdir(self.workspace.parent)), ["opentlv-workspace"]
        )

    def test_writes_the_default_report_in_the_host_build_directory(self) -> None:
        self.workspace.make_siblings()
        result = run("sibling", "--root", str(self.host), cwd=self.base)
        self.assertEqual(result.returncode, 0, result.stderr)
        path = self.host / "build" / "integration" / "sibling.json"
        self.assertEqual(
            json.loads(path.read_text(encoding="utf-8"))["status"], "passed"
        )
        # The report is ignored, so a second run still sees a clean workspace.
        self.assertEqual(
            run("sibling", "--root", str(self.host), cwd=self.base).returncode, 0
        )

    def test_report_that_cannot_be_written_exits_one(self) -> None:
        self.workspace.make_siblings()
        self.report.mkdir(parents=True)
        result = run(
            "sibling",
            "--root",
            str(self.host),
            "--report",
            str(self.report),
            cwd=self.base,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("the report cannot be written", result.stderr)

    def test_dirty_workspace_exits_one(self) -> None:
        self.workspace.make_siblings()
        write_text(self.host / "scratch.txt", "scratch\n")
        result, report = self.check("sibling")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(report["workspace"]["status"], "failed")
        self.assertIn("error: host checkout: ", result.stderr)
        self.assertIn("scratch.txt", result.stderr)
        # Once committed, the same workspace passes under its new revision.
        revision = commit_all(self.host, "Add scratch file")
        result, report = self.check("sibling")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(report["workspace"]["revision"], revision)

    def test_usage_errors_exit_two(self) -> None:
        for args in (
            (),
            ("other",),
            ("sibling", "--root", str(self.base / "missing")),
            ("remote", "--transport", "ftp"),
        ):
            with self.subTest(args=args):
                result = run(*args, cwd=self.base)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("usage:", result.stderr)
        self.assertFalse(self.report.exists())


if __name__ == "__main__":
    unittest.main()
