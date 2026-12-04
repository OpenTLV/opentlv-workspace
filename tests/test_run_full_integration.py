# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Run scripts/run_full_integration.py as a contributor or CI job would."""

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

SCRIPT = REPOSITORY_ROOT / "scripts" / "run_full_integration.py"
SCENARIOS = ("sibling", "remote")


def run(
    *args: str, cwd: Path, temporary: Path | None = None
) -> subprocess.CompletedProcess[str]:
    """Run the script with the Git isolation of the calling test.

    -B keeps Python from writing bytecode caches next to the scripts, also
    in the checks that the script starts. With ``temporary``, the checks
    use it as the system temporary directory, in which the remote scenario
    creates its checkouts.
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
class RunFullIntegrationScriptTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        isolate_git(self, self.base, remotes=self.base / "remotes")
        self.workspace = make_pinned_workspace(self.base)
        self.host = self.workspace.host
        self.output = self.host / "build" / "integration" / "full"
        # The remote scenario creates its checkouts here, so the tests can
        # see that they are removed.
        self.temporary = self.base / "temporary"
        self.temporary.mkdir()

    def full(
        self, *args: str, transport: str | None = "ssh"
    ) -> tuple[subprocess.CompletedProcess[str], dict[str, dict[str, Any]]]:
        """Run full integration and return the result and the checked reports."""
        options = [] if transport is None else ["--transport", transport]
        result = run(
            "--root",
            str(self.host),
            *options,
            *args,
            cwd=self.base,
            temporary=self.temporary,
        )
        # The remote scenario removes its checkouts, also after a failure.
        self.assertEqual(os.listdir(self.temporary), [])
        return result, self.reports()

    def reports(self) -> dict[str, dict[str, Any]]:
        """Return the report of each scenario, checked against its format."""
        reports = {}
        for scenario in SCENARIOS:
            data = (self.output / f"{scenario}.json").read_bytes()
            text = data.decode("utf-8")
            report = json.loads(text)
            self.assertEqual(report_violations(report), [])
            self.assertEqual(report["scenario"], scenario)
            # No absolute path of the test survives, not even its random name.
            self.assertNotIn(self.base.name, text)
            reports[scenario] = report
        return reports

    def protected(self) -> dict[Path, dict[str, bytes | None]]:
        """Snapshot the developer checkouts and the remotes."""
        return {
            path: snapshot(path)
            for path in (self.workspace.parent, self.workspace.remotes)
        }

    def unchanged(self, before: dict[Path, dict[str, bytes | None]]) -> None:
        after = self.protected()
        # The reports are the only files that full integration writes.
        for scenario in SCENARIOS:
            key = f"opentlv-workspace/build/integration/full/{scenario}.json"
            after[self.workspace.parent].pop(key, None)
            before[self.workspace.parent].pop(key, None)
        for directory in ("build", "build/integration", "build/integration/full"):
            after[self.workspace.parent].pop(f"opentlv-workspace/{directory}", None)
        self.assertEqual(after, before, "checkouts or remotes changed")

    def test_both_scenarios_pass_and_leave_their_reports(self) -> None:
        self.workspace.make_siblings()
        before = self.protected()
        result, reports = self.full()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.unchanged(before)
        self.assertEqual({item["status"] for item in reports.values()}, {"passed"})
        revision = run_git("rev-parse", "HEAD", cwd=self.host).strip()
        self.assertEqual(
            {item["workspace"]["revision"] for item in reports.values()}, {revision}
        )
        self.assertEqual(
            {**reports["sibling"], "scenario": "remote"}, reports["remote"]
        )
        stdout = result.stdout
        self.assertLess(
            stdout.index("== Scenario 1 of 2: sibling =="),
            stdout.index("Scenario: sibling"),
        )
        self.assertLess(
            stdout.index("Scenario: sibling"),
            stdout.index("== Scenario 2 of 2: remote =="),
        )
        self.assertLess(
            stdout.index("== Scenario 2 of 2: remote =="),
            stdout.index("Scenario: remote"),
        )
        for scenario in SCENARIOS:
            self.assertIn(
                f"  {scenario}: passed (exit status 0), report "
                f"{self.output / f'{scenario}.json'}",
                stdout,
            )
        self.assertIn(
            f"Full integration passed: both scenarios passed. Reports: {self.output}",
            stdout,
        )

    def test_repeated_runs_write_the_same_reports(self) -> None:
        self.workspace.make_siblings()
        first, _ = self.full()
        self.assertEqual(first.returncode, 0, first.stderr)
        before = {
            scenario: (self.output / f"{scenario}.json").read_bytes()
            for scenario in SCENARIOS
        }
        # The first reports are ignored by Git, so the workspace stays clean.
        second, _ = self.full()
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(
            {
                scenario: (self.output / f"{scenario}.json").read_bytes()
                for scenario in SCENARIOS
            },
            before,
        )

    def test_failed_sibling_scenario_keeps_the_remote_result(self) -> None:
        paths = self.workspace.make_siblings()
        write_text(paths["opentlv"] / "README.md", "changed\n")
        before = self.protected()
        result, reports = self.full()
        self.assertEqual(result.returncode, 1)
        self.unchanged(before)
        self.assertEqual(reports["sibling"]["status"], "failed")
        self.assertEqual(reports["remote"]["status"], "passed")
        self.assertIn("  sibling: failed (exit status 1), report ", result.stdout)
        self.assertIn("  remote: passed (exit status 0), report ", result.stdout)
        self.assertIn(
            f"error: github.com/OpenTLV/opentlv: {paths['opentlv']}: has "
            "uncommitted changes",
            result.stderr,
        )
        self.assertIn(
            "Full integration failed: 1 of 2 scenarios did not pass, 0 with "
            "rejected evidence, and 0 problem(s) across the scenarios.",
            result.stderr,
        )

    def test_missing_siblings_fail_without_being_cloned(self) -> None:
        result, reports = self.full()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(
            sorted(os.listdir(self.workspace.parent)), ["opentlv-workspace"]
        )
        self.assertEqual(reports["sibling"]["status"], "failed")
        self.assertEqual(reports["remote"]["status"], "passed")

    def test_failed_remote_scenario_keeps_the_sibling_result(self) -> None:
        # HTTPS is the default transport. The isolated Git refuses it, so the
        # fetch fails without a connection, as it would without network.
        self.workspace.make_siblings()
        before = self.protected()
        result, reports = self.full(transport=None)
        self.assertEqual(result.returncode, 1)
        self.unchanged(before)
        self.assertEqual(reports["sibling"]["status"], "passed")
        self.assertEqual(reports["remote"]["status"], "failed")
        for item in reports["remote"]["repositories"]:
            self.assertIn("git fetch failed", item["problem"])
        self.assertIn("  remote: failed (exit status 1), report ", result.stdout)
        self.assertNotIn("https://", result.stdout + result.stderr)

    def test_dirty_workspace_fails_both_scenarios(self) -> None:
        self.workspace.make_siblings()
        write_text(self.host / "scratch.txt", "scratch\n")
        result, reports = self.full()
        self.assertEqual(result.returncode, 1)
        for item in reports.values():
            self.assertEqual(item["status"], "failed")
            self.assertEqual(item["workspace"]["status"], "failed")
        self.assertIn("2 of 2 scenarios did not pass", result.stderr)
        # Once committed, both scenarios pass under the new revision.
        revision = commit_all(self.host, "Add scratch file")
        result, reports = self.full()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            {item["workspace"]["revision"] for item in reports.values()}, {revision}
        )

    def test_unresolvable_pins_fail_with_both_reports(self) -> None:
        self.workspace.make_siblings()
        pins = [
            {
                **{key: item[key] for key in ("host", "owner", "name")},
                "revision": (
                    "main"
                    if item["directory"] == "opentlv"
                    else self.workspace.revisions[item["name"]]
                ),
            }
            for item in VALID_ENTRIES
        ]
        write_text(self.host / "integration.toml", manifest_text(pins))
        commit_all(self.host, "Pin opentlv to a branch")
        result, reports = self.full()
        self.assertEqual(result.returncode, 1)
        for item in reports.values():
            self.assertEqual(item["status"], "failed")
            self.assertEqual(item["repositories"], [])
        self.assertIn("  sibling: failed (exit status 1), report ", result.stdout)
        self.assertIn(
            "error: the pinned repositories cannot be resolved, so no report can "
            "pass: integration.toml: ",
            result.stderr,
        )

    def test_report_that_cannot_be_written_rejects_the_scenario(self) -> None:
        self.workspace.make_siblings()
        output = self.base / "reports"
        # A file where the output directory should be.
        write_text(output, "not a directory\n")
        result = run(
            "--root",
            str(self.host),
            "--transport",
            "ssh",
            "--output",
            str(output),
            cwd=self.base,
            temporary=self.temporary,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("  sibling: rejected (", result.stdout)
        self.assertIn("  remote: rejected (", result.stdout)
        self.assertIn("2 with rejected evidence", result.stderr)
        self.assertEqual(output.read_text(encoding="utf-8"), "not a directory\n")

    def test_writes_reports_to_the_chosen_output_directory(self) -> None:
        self.workspace.make_siblings()
        output = self.base / "reports"
        assert SYSTEM_GIT is not None
        result = run(
            "--root",
            str(self.host),
            "--transport",
            "ssh",
            "--git",
            str(SYSTEM_GIT),
            "--output",
            str(output),
            cwd=self.base,
            temporary=self.temporary,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sorted(os.listdir(output)), ["remote.json", "sibling.json"])
        self.assertFalse(self.output.exists())
        self.assertIn(f"Reports: {output}", result.stdout)

    def test_stale_report_is_replaced_by_the_new_run(self) -> None:
        self.workspace.make_siblings()
        self.output.mkdir(parents=True)
        write_text(self.output / "sibling.json", '{"status": "passed"}\n')
        result, reports = self.full()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(reports["sibling"]["status"], "passed")

    def test_usage_errors_exit_two(self) -> None:
        for args in (
            ("sibling",),
            ("--root", str(self.base / "missing")),
            ("--transport", "ftp"),
        ):
            with self.subTest(args=args):
                result = run(*args, cwd=self.base)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("usage:", result.stderr)
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
