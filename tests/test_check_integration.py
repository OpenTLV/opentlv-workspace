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
    break_submodules,
    commit_all,
    isolate_git,
    make_pinned_workspace,
    report_violations,
    run_git,
    snapshot,
    write_text,
)

SCRIPT = REPOSITORY_ROOT / "scripts" / "check_integration.py"


def run(
    *args: str, cwd: Path, temporary: Path | None = None
) -> subprocess.CompletedProcess[str]:
    """Run the script with the Git isolation of the calling test.

    -B keeps Python from writing bytecode caches next to the scripts. With
    ``temporary``, the script uses it as the system temporary directory,
    in which the remote scenario creates its checkouts.
    """
    environment = dict(os.environ)
    if temporary is not None:
        for key in ("TMPDIR", "TEMP", "TMP"):
            environment[key] = str(temporary)
    return subprocess.run(
        [sys.executable, "-B", str(SCRIPT), *args],
        cwd=cwd,
        env=environment,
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
        # The remote scenario creates its checkouts here, so the tests can
        # see that they are removed.
        self.temporary = self.base / "temporary"
        self.temporary.mkdir()

    def check(
        self, scenario: str, *args: str, transport: str | None = "ssh"
    ) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
        """Run ``scenario`` and return the result and the checked report."""
        options = [] if transport is None else ["--transport", transport]
        result = run(
            scenario,
            "--root",
            str(self.host),
            *options,
            "--report",
            str(self.report),
            *args,
            cwd=self.base,
            temporary=self.temporary,
        )
        data = self.report.read_bytes()
        self.assertTrue(data.endswith(b"\n"))
        self.assertNotIn(b"\r", data)
        text = data.decode("utf-8")
        report = json.loads(text)
        self.assertEqual(report_violations(report), [])
        # No absolute path of the test survives, not even its random name.
        self.assertNotIn(self.base.name, text)
        # The remote scenario removes its checkouts, also after a failure.
        self.assertEqual(os.listdir(self.temporary), [])
        return result, report

    def entry(self, report: dict[str, Any], directory: str) -> dict[str, Any]:
        return next(
            item for item in report["repositories"] if item["directory"] == directory
        )

    def test_verified_submodules_exit_zero_with_a_report(self) -> None:
        self.workspace.init_submodules()
        before = snapshot(self.workspace.parent)
        result, report = self.check("existing")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual(snapshot(self.workspace.parent), before)
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["scenario"], "existing")
        revision = run_git("rev-parse", "HEAD", cwd=self.host).strip()
        self.assertIn(f"Workspace revision: {revision} (verified)", result.stdout)
        self.assertIn(
            "Checked 2 managed repositories: 2 verified, 0 failed, 0 not checked.",
            result.stdout,
        )
        self.assertIn(f"Report: {self.report}", result.stdout)

    def test_failed_checkouts_exit_one_with_actionable_evidence(self) -> None:
        # test_verification.py covers each failure; this run checks how the
        # script reports two of them.
        paths = self.workspace.init_submodules()
        run_git(
            "remote",
            "set-url",
            "origin",
            "git@github.com:Fork/.github.git",
            cwd=paths[".github"],
        )
        write_text(paths["opentlv"] / "newer.txt", "newer\n")
        newer = commit_all(paths["opentlv"], "Add a newer commit")
        before = snapshot(self.workspace.parent)
        result, report = self.check("existing")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(snapshot(self.workspace.parent), before)
        self.assertEqual(report["status"], "failed")
        github = self.entry(report, ".github")
        self.assertEqual(github["actual"]["repository"], "github.com/Fork/.github")
        self.assertEqual(github["checks"]["origin"], "failed")
        opentlv = self.entry(report, "opentlv")
        self.assertEqual(
            opentlv["expected"]["revision"], self.workspace.revisions["opentlv"]
        )
        self.assertEqual(opentlv["actual"]["revision"], newer)
        self.assertEqual(opentlv["checks"]["revision"], "failed")
        self.assertEqual(
            [item["source"] for item in report["problems"]],
            ["github.com/OpenTLV/.github", "github.com/OpenTLV/opentlv"],
        )
        self.assertIn(f"actual: {newer}", result.stdout)
        self.assertIn("0 verified, 2 failed", result.stdout)
        self.assertIn(
            f"error: github.com/OpenTLV/.github: {paths['.github']}: ", result.stderr
        )
        self.assertIn(
            f"error: github.com/OpenTLV/opentlv: {paths['opentlv']}: is at {newer}, "
            "not at the pinned commit",
            result.stderr,
        )
        self.assertIn("2 problem(s) found", result.stderr)

    def test_missing_checkouts_are_reported_not_cloned(self) -> None:
        result, report = self.check("existing")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(
            [item["status"] for item in report["repositories"]], ["failed", "failed"]
        )
        self.assertEqual(
            sorted(os.listdir(self.workspace.parent)), ["opentlv-workspace"]
        )

    def test_writes_the_default_report_in_the_host_build_directory(self) -> None:
        self.workspace.init_submodules()
        result = run("existing", "--root", str(self.host), cwd=self.base)
        self.assertEqual(result.returncode, 0, result.stderr)
        path = self.host / "build" / "integration" / "existing.json"
        self.assertEqual(
            json.loads(path.read_text(encoding="utf-8"))["status"], "passed"
        )
        # The report is ignored, so a second run still sees a clean workspace.
        self.assertEqual(
            run("existing", "--root", str(self.host), cwd=self.base).returncode, 0
        )

    def test_report_that_cannot_be_written_exits_one(self) -> None:
        self.workspace.init_submodules()
        self.report.mkdir(parents=True)
        result = run(
            "existing",
            "--root",
            str(self.host),
            "--report",
            str(self.report),
            cwd=self.base,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("the report cannot be written", result.stderr)

    def test_dirty_workspace_exits_one(self) -> None:
        self.workspace.init_submodules()
        write_text(self.host / "scratch.txt", "scratch\n")
        result, report = self.check("existing")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(report["workspace"]["status"], "failed")
        self.assertIn("error: host checkout: ", result.stderr)
        self.assertIn("scratch.txt", result.stderr)
        # Once committed, the same workspace passes under its new revision.
        revision = commit_all(self.host, "Add scratch file")
        result, report = self.check("existing")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(report["workspace"]["revision"], revision)

    def test_https_remote_run_never_contacts_a_server(self) -> None:
        # HTTPS is the default transport. The isolated Git refuses it, so the
        # fetch fails without a connection, as it would without network.
        result, report = self.check("remote", transport=None)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(
            [item["status"] for item in report["repositories"]], ["failed", "failed"]
        )
        for item in report["repositories"]:
            self.assertIn("git fetch failed", item["problem"])
        self.assertNotIn("https://", result.stdout + result.stderr)

    def test_invalid_submodules_exit_one_and_still_write_a_report(self) -> None:
        break_submodules(self.workspace.host)
        result, report = self.check("existing")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(report["workspace"]["status"], "verified")
        self.assertEqual(report["repositories"], [])
        self.assertEqual(
            {item["source"] for item in report["problems"]}, {".gitmodules"}
        )
        self.assertIn("error: .gitmodules: ", result.stderr)
        self.assertIn("Checked 0 managed repositories", result.stdout)

    def test_both_scenarios_report_the_same_checkouts(self) -> None:
        self.workspace.init_submodules()
        before = {
            path: snapshot(path)
            for path in (self.workspace.parent, self.workspace.remotes)
        }
        existing_result, existing = self.check("existing")
        remote_result, remote = self.check("remote")
        self.assertEqual(existing_result.returncode, 0, existing_result.stderr)
        self.assertEqual(remote_result.returncode, 0, remote_result.stderr)
        self.assertEqual(remote["status"], "passed")
        self.assertEqual({**existing, "scenario": "remote"}, remote)
        # The remote run created its checkouts in the temporary directory,
        # which check() has found empty again, and changed nothing else.
        self.assertEqual(
            {path: snapshot(path) for path in before}, before, "checkouts changed"
        )
        self.assertIn(f"Checkouts: {self.temporary}{os.sep}", remote_result.stdout)
        self.assertIn(", removed", remote_result.stdout)

    def test_usage_errors_exit_two(self) -> None:
        for args in (
            (),
            ("other",),
            ("existing", "--root", str(self.base / "missing")),
            ("remote", "--transport", "ftp"),
        ):
            with self.subTest(args=args):
                result = run(*args, cwd=self.base)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("usage:", result.stderr)
        self.assertFalse(self.report.exists())


if __name__ == "__main__":
    unittest.main()
