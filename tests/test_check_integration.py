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
    VALID_ENTRIES,
    commit_all,
    isolate_git,
    make_pinned_workspace,
    manifest_text,
    report_violations,
    run_git,
    snapshot,
    write_text,
)

SCRIPT = REPOSITORY_ROOT / "scripts" / "check_integration.py"
UNKNOWN_COMMIT = "3" * 40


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

    def pin(self, directory: str, revision: str) -> None:
        """Commit a host manifest that pins ``directory`` to ``revision``."""
        pins = [
            {
                **{key: item[key] for key in ("host", "owner", "name")},
                "revision": (
                    revision
                    if item["directory"] == directory
                    else self.workspace.revisions[item["name"]]
                ),
            }
            for item in VALID_ENTRIES
        ]
        write_text(self.host / "integration.toml", manifest_text(pins))
        commit_all(self.host, f"Pin {directory} to {revision}")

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

    def test_wrong_origin_exits_one_and_records_the_found_repository(self) -> None:
        paths = self.workspace.make_siblings()
        run_git(
            "remote",
            "set-url",
            "origin",
            "git@github.com:Fork/opentlv.git",
            cwd=paths["opentlv"],
        )
        before = snapshot(self.workspace.parent)
        result, report = self.check("sibling")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(snapshot(self.workspace.parent), before)
        opentlv = self.entry(report, "opentlv")
        self.assertEqual(opentlv["status"], "failed")
        self.assertEqual(opentlv["actual"]["repository"], "github.com/Fork/opentlv")
        self.assertEqual(opentlv["checks"]["origin"], "failed")
        self.assertIn(
            f"error: github.com/OpenTLV/opentlv: {paths['opentlv']}: ", result.stderr
        )
        self.assertEqual(self.entry(report, ".github")["status"], "verified")

    def test_other_revision_exits_one_and_records_the_actual_commit(self) -> None:
        paths = self.workspace.make_siblings()
        write_text(paths["opentlv"] / "newer.txt", "newer\n")
        newer = commit_all(paths["opentlv"], "Add a newer commit")
        before = snapshot(self.workspace.parent)
        result, report = self.check("sibling")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(snapshot(self.workspace.parent), before)
        opentlv = self.entry(report, "opentlv")
        self.assertEqual(
            opentlv["expected"]["revision"], self.workspace.revisions["opentlv"]
        )
        self.assertEqual(opentlv["actual"]["revision"], newer)
        self.assertEqual(opentlv["checks"]["revision"], "failed")
        self.assertIn(f"actual: {newer}", result.stdout)
        self.assertIn(f"is at {newer}, not at the pinned commit", result.stderr)

    def test_remote_run_removes_its_checkouts_and_changes_nothing_else(
        self,
    ) -> None:
        self.workspace.make_siblings()
        before = {
            path: snapshot(path)
            for path in (self.workspace.parent, self.workspace.remotes)
        }
        result, report = self.check("remote")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(report["status"], "passed")
        self.assertEqual(
            {path: snapshot(path) for path in before}, before, "checkouts changed"
        )
        # The checkouts were created in the temporary directory, which
        # check() has found empty again.
        self.assertIn(f"Checkouts: {self.temporary}{os.sep}", result.stdout)

    def test_unknown_pinned_commit_fails_the_remote_run(self) -> None:
        self.pin("opentlv", UNKNOWN_COMMIT)
        result, report = self.check("remote")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.entry(report, ".github")["status"], "verified")
        opentlv = self.entry(report, "opentlv")
        self.assertEqual(opentlv["status"], "failed")
        self.assertEqual(opentlv["actual"], {"repository": None, "revision": None})
        self.assertIn("git fetch failed", opentlv["problem"])
        self.assertIn("1 verified, 1 failed", result.stdout)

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

    def test_invalid_manifest_exits_one_and_still_writes_a_report(self) -> None:
        self.workspace.make_siblings()
        self.pin("opentlv", "main")
        result, report = self.check("sibling")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(report["workspace"]["status"], "verified")
        self.assertEqual(report["repositories"], [])
        self.assertEqual(
            {item["source"] for item in report["problems"]}, {"integration.toml"}
        )
        self.assertIn("error: integration.toml: ", result.stderr)
        self.assertIn("Checked 0 managed repositories", result.stdout)

    def test_both_scenarios_report_the_same_checkouts(self) -> None:
        self.workspace.make_siblings()
        sibling_result, sibling = self.check("sibling")
        remote_result, remote = self.check("remote")
        self.assertEqual(sibling_result.returncode, 0, sibling_result.stderr)
        self.assertEqual(remote_result.returncode, 0, remote_result.stderr)
        self.assertEqual({**sibling, "scenario": "remote"}, remote)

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
