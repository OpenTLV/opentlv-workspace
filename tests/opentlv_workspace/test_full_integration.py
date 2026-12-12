# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Run full integration against a fake check that writes chosen reports."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from opentlv_workspace import full_integration
from opentlv_workspace.coverage import RuntimeContract
from opentlv_workspace.full_integration import (
    SCENARIOS,
    CoverageClass,
    FullResult,
    RepositoryCoverage,
    ScenarioOutcome,
    ScenarioResult,
    SmokeOutcome,
    SmokeResult,
    check_command,
    compare_scenarios,
    compare_smoke,
    read_pins,
    read_report,
    remove_report,
    report_problems,
    repository_coverage,
    run_full_integration,
    run_scenario,
    run_smoke,
    smoke_command,
    smoke_problems,
)
from opentlv_workspace.remotes import Transport
from opentlv_workspace.selection import Scenario
from tests.support import (
    REPOSITORY_CHECKS,
    SMOKE_STEPS,
    SYSTEM_GIT,
    WORKSPACE_CHECKS,
    break_submodules,
    commit_all,
    isolate_git,
    make_host,
    report_violations,
    run_git,
    smoke_report_violations,
    write_text,
)

WORKSPACE_REVISION = "a" * 40
OTHER_REVISION = "b" * 40
PINS = (
    (".github", "github.com/OpenTLV/.github", "1" * 40),
    ("opentlv", "github.com/OpenTLV/opentlv", "2" * 40),
)

# Stands in for scripts/check_integration.py and scripts/run_core_smoke.py.
# It logs its arguments, writes the report text that behavior.json gives for
# its scenario, or for "smoke" if it was given --output as the smoke is, if
# any, and exits with the status given there.
FAKE_CHECK = """import json
import sys
from pathlib import Path

here = Path(__file__).parent
args = sys.argv[1:]
with open(here / "calls.log", "a", encoding="utf-8") as log:
    log.write(json.dumps(args) + "\\n")
behavior = json.loads((here / "behavior.json").read_text(encoding="utf-8"))
if "--output" in args:
    plan = behavior["smoke"]
    report = Path(args[args.index("--output") + 1]) / "report.json"
else:
    plan = behavior[args[0]]
    report = Path(args[args.index("--report") + 1])
if plan["text"] is not None:
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(plan["text"], encoding="utf-8")
sys.exit(plan["exit"])
"""


def make_report(
    scenario: str,
    *,
    status: str = "passed",
    workspace_revision: str | None = WORKSPACE_REVISION,
    pins: tuple[tuple[str, str, str], ...] = PINS,
) -> dict[str, Any]:
    """Return a report in the documented format.

    A failed report has the last pinned repository at another commit.
    """
    entries = []
    problems = []
    for index, (directory, repository, revision) in enumerate(pins):
        failed = status == "failed" and index == len(pins) - 1
        problem = (
            f"is at {OTHER_REVISION}, not at the pinned commit" if failed else None
        )
        entries.append(
            {
                "directory": directory,
                "expected": {"repository": repository, "revision": revision},
                "actual": {
                    "repository": repository,
                    "revision": OTHER_REVISION if failed else revision,
                },
                "status": "failed" if failed else "verified",
                "checks": {
                    check: (
                        "passed"
                        if not failed or position < 2
                        else ("failed" if position == 2 else "not-run")
                    )
                    for position, check in enumerate(REPOSITORY_CHECKS)
                },
                "problem": problem,
            }
        )
        if problem is not None:
            problems.append(
                {
                    "source": repository,
                    "location": f"<checkouts>/{directory}",
                    "message": problem,
                }
            )
    return {
        "schema": "opentlv-integration-provenance",
        "schema_version": 2,
        "status": status,
        "scenario": scenario,
        "workspace": {
            "revision": workspace_revision,
            "status": "verified",
            "checks": dict.fromkeys(WORKSPACE_CHECKS, "passed"),
            "problem": None,
        },
        "repositories": entries,
        "problems": problems,
    }


def make_smoke_report(
    scenario: str = "remote",
    *,
    status: str = "passed",
    workspace_revision: str | None = WORKSPACE_REVISION,
    pin: tuple[str, str, str] = PINS[1],
) -> dict[str, Any]:
    """Return a Core smoke report in the documented format.

    A failed report has a failed build step, and an unavailable one no
    CMake.
    """
    directory, repository, revision = pin
    identity = {"repository": repository, "revision": revision}
    steps = []
    for position, name in enumerate(SMOKE_STEPS):
        ran = status == "passed" or (status == "failed" and position < 2)
        failed_step = status == "failed" and position == 1
        steps.append(
            {
                "name": name,
                "outcome": (
                    "failed" if failed_step else ("passed" if ran else "not-run")
                ),
                "exit_status": (2 if failed_step else 0) if ran else None,
                "command": ["cmake", name] if ran else None,
                "log": f"logs/{name}.log" if ran else None,
                "problem": (
                    "cmake failed with exit status 2; see logs/build.log"
                    if failed_step
                    else None
                ),
            }
        )
    problems = []
    if status == "failed":
        problems.append(
            {
                "source": "core smoke",
                "location": "build",
                "message": "cmake failed with exit status 2; see logs/build.log",
            }
        )
    elif status == "unavailable":
        problems.append(
            {"source": "cmake", "location": None, "message": "cmake not found"}
        )
    return {
        "schema": "opentlv-core-smoke",
        "schema_version": 2,
        "status": status,
        "scenario": scenario,
        "workspace": {
            "revision": workspace_revision,
            "status": "verified",
            "checks": dict.fromkeys(WORKSPACE_CHECKS, "passed"),
            "problem": None,
        },
        "repository": {
            "directory": directory,
            "expected": identity,
            "actual": dict(identity),
            "status": "verified",
            "checks": dict.fromkeys(REPOSITORY_CHECKS, "passed"),
            "problem": None,
        },
        "toolchain": {
            "system": "Linux",
            "machine": "x86_64",
            "cmake": None if status == "unavailable" else "3.31.6",
            "c_compiler": None if status == "unavailable" else "GNU 13.3.0",
            "cxx_compiler": None if status == "unavailable" else "GNU 13.3.0",
        },
        "steps": steps,
        "source_unchanged": None if status == "unavailable" else True,
        "problems": problems,
    }


def passed(scenario: Scenario) -> tuple[int, dict[str, Any]]:
    return 0, make_report(scenario.value)


def failed(scenario: Scenario) -> tuple[int, dict[str, Any]]:
    return 1, make_report(scenario.value, status="failed")


# The exit status of the smoke for each status of its report.
SMOKE_EXITS = {"passed": 0, "failed": 1, "unavailable": 3}


def smoke(status: str = "passed", **options: Any) -> tuple[int, dict[str, Any]]:
    return SMOKE_EXITS[status], make_smoke_report(status=status, **options)


def result(
    scenario: Scenario, report: dict[str, Any] | None, *problems: str
) -> ScenarioResult:
    """Return a scenario result that exited with 0 and was judged by hand."""
    return ScenarioResult(scenario, Path(f"{scenario}.json"), 0, report, problems)


class FakeCheckTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.script = self.base / "check" / "check_integration.py"
        self.script.parent.mkdir()
        write_text(self.script, FAKE_CHECK)
        # The committed Gitlinks of make_host() pin PINS.
        if SYSTEM_GIT is None:
            self.skipTest("Git is not installed")
        isolate_git(self, self.base)
        self.root = make_host(self.base)
        commit_all(self.root, "Add fixture workspace")
        self.output = self.base / "output"
        self.behave(existing=passed(Scenario.EXISTING), remote=passed(Scenario.REMOTE))

    def behave(self, **plans: tuple[int, object]) -> None:
        """Set the exit status and report of the fake check per scenario.

        ``smoke`` sets those of the fake smoke, which passes by default. A
        report is a JSON object, raw text, or ``None`` for no report.
        """
        plans.setdefault("smoke", smoke())
        behavior = {}
        for scenario, (status, report) in plans.items():
            text = report if isinstance(report, str | None) else json.dumps(report)
            behavior[scenario] = {"exit": status, "text": text}
        write_text(self.script.parent / "behavior.json", json.dumps(behavior))

    def calls(self) -> list[list[str]]:
        log = self.script.parent / "calls.log"
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text("utf-8").splitlines()]

    def run_all(self, **options: Any) -> FullResult:
        return run_full_integration(
            self.root,
            self.output,
            Transport.SSH,
            script=self.script,
            smoke_script=self.script,
            **options,
        )

    def run_one(self, scenario: Scenario) -> ScenarioResult:
        return run_scenario(
            scenario, self.root, self.output, PINS, Transport.SSH, script=self.script
        )

    def assert_rejected(self, result: ScenarioResult, *fragments: str) -> None:
        self.assertIs(result.outcome, ScenarioOutcome.REJECTED)
        text = "\n".join(result.problems)
        for fragment in fragments:
            self.assertIn(fragment, text)


class RunFullIntegrationTest(FakeCheckTest):
    def test_fixture_reports_follow_the_documented_format(self) -> None:
        for scenario in SCENARIOS:
            for status in ("passed", "failed"):
                with self.subTest(scenario=scenario, status=status):
                    report = make_report(scenario.value, status=status)
                    self.assertEqual(report_violations(report), [])

    def test_both_scenarios_pass(self) -> None:
        announced: list[Scenario] = []
        result = self.run_all(announce=announced.append)
        self.assertTrue(result.passed)
        self.assertEqual(result.problems, ())
        self.assertEqual(announced, list(SCENARIOS))
        self.assertEqual(
            [
                (item.scenario, item.outcome, item.returncode)
                for item in result.scenarios
            ],
            [
                (Scenario.EXISTING, ScenarioOutcome.PASSED, 0),
                (Scenario.REMOTE, ScenarioOutcome.PASSED, 0),
            ],
        )
        for item in result.scenarios:
            self.assertEqual(item.report_path, self.output / f"{item.scenario}.json")
            self.assertEqual(item.report, make_report(item.scenario.value))
        self.assertEqual(
            result.coverage,
            (
                RepositoryCoverage(*PINS[0], RuntimeContract.NONE, SCENARIOS),
                RepositoryCoverage(*PINS[1], RuntimeContract.CORE_SMOKE, SCENARIOS),
            ),
        )

    def test_runs_the_check_once_per_scenario_with_the_options(self) -> None:
        git = self.base / "bin" / "git"
        run_full_integration(
            self.root, self.output, Transport.SSH, git=git, script=self.script
        )
        self.assertEqual(
            self.calls(),
            [
                [
                    scenario.value,
                    "--root",
                    str(self.root),
                    "--transport",
                    "ssh",
                    "--report",
                    str(self.output / f"{scenario.value}.json"),
                    "--git",
                    str(git),
                ]
                for scenario in SCENARIOS
            ],
        )

    def test_a_failed_scenario_does_not_stop_or_change_the_other(self) -> None:
        self.behave(existing=failed(Scenario.EXISTING), remote=passed(Scenario.REMOTE))
        result = self.run_all()
        self.assertFalse(result.passed)
        self.assertEqual(
            [item.outcome for item in result.scenarios],
            [ScenarioOutcome.FAILED, ScenarioOutcome.PASSED],
        )
        self.assertEqual(result.problems, ())
        self.assertEqual(len(self.calls()), 2)
        # The evidence of the failure is kept.
        existing = json.loads((self.output / "existing.json").read_text("utf-8"))
        self.assertEqual(existing["status"], "failed")

    def test_both_scenarios_can_fail(self) -> None:
        self.behave(existing=failed(Scenario.EXISTING), remote=failed(Scenario.REMOTE))
        result = self.run_all()
        self.assertFalse(result.passed)
        self.assertEqual(
            [item.outcome for item in result.scenarios],
            [ScenarioOutcome.FAILED, ScenarioOutcome.FAILED],
        )

    def test_rejected_evidence_fails_the_run(self) -> None:
        self.behave(existing=passed(Scenario.EXISTING), remote=(0, None))
        result = self.run_all()
        self.assertFalse(result.passed)
        self.assertEqual(
            [item.outcome for item in result.scenarios],
            [ScenarioOutcome.PASSED, ScenarioOutcome.REJECTED],
        )

    def test_reports_with_different_workspace_revisions_fail_the_run(self) -> None:
        remote = make_report("remote", workspace_revision=OTHER_REVISION)
        self.behave(existing=passed(Scenario.EXISTING), remote=(0, remote))
        result = self.run_all()
        self.assertFalse(result.passed)
        self.assertEqual(
            result.problems,
            (
                f"the scenarios record different workspace revisions (existing "
                f"{WORKSPACE_REVISION}, remote {OTHER_REVISION})",
            ),
        )

    def test_matching_reports_that_miss_a_pinned_repository_fail(self) -> None:
        # Both reports agree with each other, but not with the Gitlinks.
        for status in ("passed", "failed"):
            with self.subTest(status=status):
                code = 0 if status == "passed" else 1
                self.behave(
                    **{
                        scenario.value: (
                            code,
                            make_report(scenario.value, status=status, pins=PINS[:1]),
                        )
                        for scenario in SCENARIOS
                    }
                )
                result = self.run_all()
                self.assertFalse(result.passed)
                self.assertEqual(result.problems, ())
                for item in result.scenarios:
                    self.assert_rejected(
                        item, "does not list opentlv, which the Gitlinks pin"
                    )

    def test_matching_reports_with_another_revision_fail(self) -> None:
        other = (PINS[0], (PINS[1][0], PINS[1][1], "3" * 40))
        self.behave(
            **{
                scenario.value: (0, make_report(scenario.value, pins=other))
                for scenario in SCENARIOS
            }
        )
        result = self.run_all()
        self.assertFalse(result.passed)
        for item in result.scenarios:
            self.assert_rejected(
                item,
                "expects another repository or revision than the Gitlinks for opentlv",
            )

    def test_pins_that_cannot_be_resolved_fail_the_run(self) -> None:
        break_submodules(self.root)
        result = self.run_all()
        self.assertFalse(result.passed)
        self.assertTrue(result.problems)
        self.assertTrue(
            all(
                problem.startswith(
                    "the pinned repositories cannot be resolved, so no report can "
                    "pass: .gitmodules: "
                )
                for problem in result.problems
            ),
            result.problems,
        )
        # The checks still ran and left their reports, which cannot pass.
        self.assertEqual(len(self.calls()), 2)
        for item in result.scenarios:
            self.assert_rejected(
                item,
                "says passed, but the pinned repositories of the host checkout "
                "cannot be resolved",
            )

    def test_a_result_without_every_scenario_does_not_pass(self) -> None:
        result = self.run_all()
        partial = FullResult(result.scenarios[:1], ())
        self.assertFalse(partial.passed)


class RunScenarioTest(FakeCheckTest):
    def test_missing_report_is_rejected(self) -> None:
        for status in (0, 1):
            with self.subTest(status=status):
                self.behave(existing=(status, None))
                result = self.run_one(Scenario.EXISTING)
                self.assert_rejected(
                    result,
                    "no report was written",
                    f"the check exited with status {status}",
                )
                self.assertIsNone(result.report)
                self.assertEqual(result.returncode, status)

    def test_an_earlier_report_is_removed_before_the_check(self) -> None:
        path = self.output / "existing.json"
        path.parent.mkdir(parents=True)
        write_text(path, json.dumps(make_report("existing")))
        self.behave(existing=(0, None))
        result = self.run_one(Scenario.EXISTING)
        self.assert_rejected(result, "no report was written")
        self.assertFalse(path.exists())

    def test_an_earlier_report_that_cannot_be_removed_stops_the_scenario(
        self,
    ) -> None:
        path = self.output / "existing.json"
        path.mkdir(parents=True)
        result = self.run_one(Scenario.EXISTING)
        self.assert_rejected(
            result,
            "the report of an earlier run cannot be removed",
            "the scenario was not run",
        )
        self.assertNotIn(str(path), " ".join(result.problems))
        self.assertIsNone(result.returncode)
        self.assertEqual(self.calls(), [])

    def test_whether_a_report_was_written_is_recorded_when_it_is_read(self) -> None:
        for report, written in (
            (None, False),
            ("{", True),
            (json.dumps(make_report("existing")), True),
        ):
            with self.subTest(report=report):
                self.behave(existing=(0, report))
                result = self.run_one(Scenario.EXISTING)
                self.assertIs(result.written, written)
                self.assertIs(result.report_written, written)
        # A parsed report was written, also in a result built by hand.
        built = ScenarioResult(Scenario.EXISTING, Path("s.json"), 0, make_report("s"))
        self.assertTrue(built.report_written)

    def test_only_an_existing_report_needs_removal(self) -> None:
        # No report can exist below a missing directory or below a file,
        # which POSIX reports as NotADirectoryError and Windows as
        # FileNotFoundError; both leave nothing to remove.
        blocker = self.base / "blocker"
        write_text(blocker, "not a directory\n")
        for path in (self.base / "missing" / "r.json", blocker / "r.json"):
            with self.subTest(path=path):
                remove_report(path)
        report = self.base / "r.json"
        write_text(report, "{}\n")
        remove_report(report)
        self.assertFalse(report.exists())
        # A directory is not a report that can be removed.
        (self.base / "d.json").mkdir()
        with self.assertRaises(OSError):
            remove_report(self.base / "d.json")
        self.assertEqual(blocker.read_text("utf-8"), "not a directory\n")

    def test_a_report_below_a_file_is_not_stale(self) -> None:
        # The check runs, cannot write its report, and is rejected for that.
        write_text(self.output, "not a directory\n")
        self.behave(existing=(1, None))
        result = self.run_one(Scenario.EXISTING)
        self.assert_rejected(
            result, "no report was written; the check exited with status 1"
        )
        self.assertEqual(len(self.calls()), 1)

    def test_a_check_that_cannot_start_is_rejected(self) -> None:
        with mock.patch.object(
            full_integration.subprocess,
            "run",
            side_effect=FileNotFoundError(2, "No such file or directory"),
        ):
            result = self.run_one(Scenario.REMOTE)
        self.assert_rejected(
            result,
            f"the check {self.script} cannot be started: No such file or directory",
        )
        self.assertIsNone(result.returncode)
        self.assertIsNone(result.duration)

    def test_unreadable_reports_are_rejected(self) -> None:
        for text, expected in (
            ("{", "is not UTF-8 encoded JSON"),
            ("[]", "is not a JSON object"),
            ("null", "is not a JSON object"),
        ):
            with self.subTest(text=text):
                self.behave(existing=(0, text))
                self.assert_rejected(self.run_one(Scenario.EXISTING), expected)

    def test_report_that_is_not_utf8_is_rejected(self) -> None:
        path = self.base / "report.json"
        path.write_bytes(b'{"schema": "\xff"}')
        self.assertEqual(
            read_report(path), (None, "the report is not UTF-8 encoded JSON")
        )

    def test_exit_status_must_match_the_report(self) -> None:
        for status, report, expected in (
            (
                0,
                make_report("existing", status="failed"),
                "says failed, but the check exited with status 0",
            ),
            (
                1,
                make_report("existing"),
                "says passed, but the check exited with status 1",
            ),
            (2, make_report("existing", status="failed"), "unexpected status 2"),
            (-9, make_report("existing", status="failed"), "unexpected status -9"),
        ):
            with self.subTest(status=status):
                result = ScenarioResult(
                    Scenario.EXISTING,
                    self.output / "existing.json",
                    status,
                    report,
                    tuple(report_problems(report, Scenario.EXISTING, status, PINS)),
                )
                self.assert_rejected(result, expected)

    def test_unexpected_exit_status_of_the_check_is_rejected(self) -> None:
        self.behave(existing=(3, make_report("existing", status="failed")))
        result = self.run_one(Scenario.EXISTING)
        self.assert_rejected(result, "unexpected status 3")
        self.assertEqual(result.returncode, 3)


class ReportProblemsTest(unittest.TestCase):
    def problems(
        self, report: dict[str, Any], *, status: int | None = None
    ) -> list[str]:
        if status is None:
            status = 0 if report.get("status") == "passed" else 1
        return report_problems(report, Scenario.EXISTING, status, PINS)

    def test_documented_reports_are_accepted(self) -> None:
        self.assertEqual(self.problems(make_report("existing")), [])
        self.assertEqual(self.problems(make_report("existing", status="failed")), [])

    def test_failed_report_without_a_workspace_revision_is_accepted(self) -> None:
        report = make_report("existing", status="failed", workspace_revision=None)
        self.assertEqual(self.problems(report), [])

    def test_other_formats_and_versions_are_rejected(self) -> None:
        for key, value in (
            ("schema", "other"),
            ("schema_version", 1),
            ("schema_version", True),
            ("schema_version", "2"),
        ):
            with self.subTest(key=key, value=value):
                report = make_report("existing")
                report[key] = value
                self.assertEqual(
                    self.problems(report),
                    ["is not an opentlv-integration-provenance report of version 2"],
                )
        report = make_report("existing")
        del report["schema"]
        self.assertEqual(len(self.problems(report)), 1)

    def test_malformed_reports_are_rejected(self) -> None:
        def change(path: tuple[object, ...], value: object) -> dict[str, Any]:
            report = make_report("existing")
            target: Any = report
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = value
            return report

        for path, value, expected in (
            (("status",), None, "status is not a string"),
            (("scenario",), 1, "scenario is not a string"),
            (("workspace",), [], "workspace is not an object"),
            (("workspace", "status"), None, "workspace.status is not a string"),
            (("workspace", "revision"), "abc", "workspace.revision is not null"),
            (("repositories",), {}, "repositories is not a list"),
            (("repositories", 0), "x", "repositories[0] is not an object"),
            (("repositories", 0, "directory"), None, "repositories[0].directory"),
            (
                ("workspace", "checks"),
                {"checkout": "passed"},
                "workspace.checks does not list the checks checkout, revision",
            ),
            (
                ("repositories", 1, "checks"),
                None,
                "repositories[1].checks does not list the checks checkout, origin",
            ),
            (
                ("repositories", 0, "checks", "origin"),
                "skipped",
                "repositories[0].checks has an outcome that is not passed",
            ),
            (
                ("repositories", 0, "checks", "origin"),
                ["passed"],
                "repositories[0].checks has an outcome that is not passed",
            ),
            (("repositories", 1, "status"), 1, "repositories[1].status"),
            (("repositories", 0, "expected"), None, "repositories[0].expected is not"),
            (
                ("repositories", 0, "actual"),
                {"revision": None},
                "repositories[0].actual",
            ),
            (
                ("repositories", 0, "expected", "revision"),
                "main",
                "repositories[0].expected does not name a pinned commit",
            ),
            (("problems",), None, "problems is not a list"),
        ):
            with self.subTest(path=path):
                problems = self.problems(change(path, value), status=0)
                self.assertEqual(len(problems), 1, problems)
                self.assertTrue(problems[0].startswith("is malformed: "), problems)
                self.assertIn(expected, problems[0])

    def test_report_of_another_scenario_is_rejected(self) -> None:
        self.assertEqual(
            self.problems(make_report("remote")),
            ["records the 'remote' scenario, not 'existing'"],
        )

    def test_unknown_status_is_rejected(self) -> None:
        report = make_report("existing")
        report["status"] = "skipped"
        self.assertIn(
            "has the unknown status 'skipped'", self.problems(report, status=0)
        )

    def test_passed_report_must_show_every_check_passed(self) -> None:
        def passed_report(**changes: Any) -> dict[str, Any]:
            report = make_report("existing", status="failed")
            report["status"] = "passed"
            report.update(changes)
            return report

        report = passed_report()
        self.assertIn("says passed, but opentlv is failed", self.problems(report))
        self.assertIn("says passed, but lists 1 problem(s)", self.problems(report))

        report = make_report("existing")
        report["repositories"][1]["actual"]["repository"] = "github.com/Fork/opentlv"
        self.assertEqual(
            self.problems(report),
            [
                "says passed, but the actual repository or revision of opentlv "
                "is not the pinned one"
            ],
        )

        report = make_report("existing")
        report["workspace"]["status"] = "not-checked"
        self.assertEqual(
            self.problems(report), ["says passed, but the workspace is not-checked"]
        )

        report = make_report("existing", workspace_revision=None)
        self.assertEqual(
            self.problems(report), ["says passed, but records no workspace revision"]
        )

        report = make_report("existing", pins=())
        self.assertEqual(
            self.problems(report),
            [
                "says passed, but lists no pinned repository",
                "does not list .github, opentlv, which the Gitlinks pin",
            ],
        )

    def test_passed_report_with_a_failed_check_is_rejected(self) -> None:
        # The status of each entry says verified, but a check failed.
        report = make_report("existing")
        report["repositories"][1]["checks"]["origin"] = "failed"
        self.assertEqual(
            self.problems(report),
            ["says passed, but the origin check of opentlv is failed"],
        )
        report = make_report("existing")
        report["workspace"]["checks"]["clean-work-tree"] = "not-run"
        self.assertEqual(
            self.problems(report),
            ["says passed, but the clean-work-tree check of the workspace is not-run"],
        )

    def test_reports_must_list_exactly_the_pins(self) -> None:
        extra = (*PINS, ("other", "github.com/OpenTLV/other", "4" * 40))
        for name, pins, status, expected in (
            (
                "missing",
                PINS[1:],
                "passed",
                ["does not list .github, which the Gitlinks pin"],
            ),
            (
                "extra",
                extra,
                "passed",
                ["lists other, which the Gitlinks do not pin"],
            ),
            (
                "other repository",
                (PINS[0], (PINS[1][0], "github.com/Fork/opentlv", PINS[1][2])),
                "passed",
                [
                    "expects another repository or revision than the Gitlinks "
                    "for opentlv"
                ],
            ),
            (
                "order",
                (PINS[1], PINS[0]),
                "passed",
                [
                    "does not list the repositories of the Gitlinks once "
                    "each, in .gitmodules order"
                ],
            ),
            (
                "twice",
                (*PINS, PINS[1]),
                "failed",
                [
                    "does not list the repositories of the Gitlinks once "
                    "each, in .gitmodules order"
                ],
            ),
            (
                "failed, missing",
                PINS[:1],
                "failed",
                ["does not list opentlv, which the Gitlinks pin"],
            ),
        ):
            with self.subTest(name):
                report = make_report("existing", status=status, pins=pins)
                self.assertEqual(self.problems(report), expected)

    def test_failed_report_without_repositories_is_accepted(self) -> None:
        # The check lists no repository when it cannot resolve its plan.
        report = make_report("existing", status="failed")
        report["repositories"] = []
        report["problems"] = [
            {"source": "git", "location": None, "message": "Git is not installed"}
        ]
        self.assertEqual(self.problems(report), [])

    def test_unknown_pins_reject_passed_reports_only(self) -> None:
        passed_report = make_report("existing")
        self.assertEqual(
            report_problems(passed_report, Scenario.EXISTING, 0, None),
            [
                "says passed, but the pinned repositories of the host checkout "
                "cannot be resolved"
            ],
        )
        failed_report = make_report("existing", status="failed")
        self.assertEqual(report_problems(failed_report, Scenario.EXISTING, 1, None), [])

    def test_failed_report_must_list_a_problem(self) -> None:
        report = make_report("existing", status="failed")
        report["problems"] = []
        self.assertEqual(self.problems(report), ["says failed, but lists no problem"])

    def test_outcome_follows_the_exit_status_and_evidence(self) -> None:
        report = make_report("remote")
        result = ScenarioResult(Scenario.REMOTE, Path("r.json"), 0, report)
        self.assertIs(result.outcome, ScenarioOutcome.PASSED)
        self.assertIs(
            ScenarioResult(Scenario.REMOTE, Path("r.json"), 1, report).outcome,
            ScenarioOutcome.FAILED,
        )
        self.assertIs(
            ScenarioResult(Scenario.REMOTE, Path("r.json"), 0, None).outcome,
            ScenarioOutcome.REJECTED,
        )

    def test_only_an_accepted_report_is_evidence(self) -> None:
        report = make_report("remote")
        accepted = result(Scenario.REMOTE, report)
        self.assertIs(accepted.evidence, report)
        self.assertTrue(accepted.accepted)
        for rejected in (
            result(Scenario.REMOTE, report, "bad"),
            result(Scenario.REMOTE, None),
        ):
            with self.subTest(rejected=rejected):
                self.assertIsNone(rejected.evidence)
                self.assertFalse(rejected.accepted)


class ReadPinsTest(unittest.TestCase):
    def setUp(self) -> None:
        if SYSTEM_GIT is None:
            self.skipTest("Git is not installed")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        isolate_git(self, base)
        self.root = make_host(base)

    def test_returns_the_pins_of_head_in_gitmodules_order(self) -> None:
        commit_all(self.root, "Add fixture workspace")
        self.assertEqual(read_pins(self.root, SYSTEM_GIT), (PINS, []))

    def test_staged_changes_do_not_change_the_pins(self) -> None:
        commit_all(self.root, "Add fixture workspace")
        run_git(
            "update-index",
            "--cacheinfo",
            f"160000,{'3' * 40},repos/opentlv",
            cwd=self.root,
        )
        self.assertEqual(read_pins(self.root, SYSTEM_GIT), (PINS, []))

    def test_invalid_submodules_give_no_pins(self) -> None:
        commit_all(self.root, "Add fixture workspace")
        break_submodules(self.root)
        pins, problems = read_pins(self.root, SYSTEM_GIT)
        self.assertIsNone(pins)
        self.assertTrue(problems)
        self.assertTrue(all(".gitmodules" in problem for problem in problems))

    def test_host_without_a_commit_gives_no_pins(self) -> None:
        pins, problems = read_pins(self.root, SYSTEM_GIT)
        self.assertIsNone(pins)
        self.assertEqual(len(problems), 1)


class CompareScenariosTest(unittest.TestCase):
    def test_rejected_reports_are_not_compared(self) -> None:
        existing = result(Scenario.EXISTING, make_report("existing"))
        remote = make_report("remote", workspace_revision=OTHER_REVISION)
        self.assertEqual(
            compare_scenarios([existing, result(Scenario.REMOTE, remote, "bad")]), []
        )
        self.assertEqual(
            compare_scenarios([existing, result(Scenario.REMOTE, None, "none")]), []
        )

    def test_failed_reports_are_compared(self) -> None:
        existing = make_report("existing", status="failed", workspace_revision=None)
        remote = make_report("remote", status="failed")
        self.assertEqual(
            compare_scenarios(
                [
                    result(Scenario.EXISTING, existing),
                    result(Scenario.REMOTE, remote),
                ]
            ),
            [
                "the scenarios record different workspace revisions (existing none, "
                f"remote {WORKSPACE_REVISION})"
            ],
        )


class RepositoryCoverageTest(FakeCheckTest):
    def verified(self, result: FullResult) -> dict[str, tuple[Scenario, ...]]:
        return {item.directory: item.verified for item in result.coverage}

    def test_community_checkout_failure_blocks_full_integration(self) -> None:
        # The community repository is the first pin; fail it in the existing
        # scenario only.
        report = make_report("existing", status="failed", pins=PINS[:1])
        core = make_report("existing", pins=PINS[1:])["repositories"]
        report["repositories"].extend(core)
        self.behave(existing=(1, report), remote=passed(Scenario.REMOTE))
        result = self.run_all()
        self.assertFalse(result.passed)
        self.assertEqual(
            self.verified(result),
            {".github": (Scenario.REMOTE,), "opentlv": SCENARIOS},
        )
        self.assertEqual(report_violations(report), [])
        community = result.coverage[0]
        self.assertFalse(community.complete)
        self.assertEqual(
            community.summary,
            "incomplete: verified in remote only, not in existing; no runtime "
            "contract, so nothing from it is ever run",
        )

    def test_failed_scenario_verifies_only_the_checkouts_it_passed(self) -> None:
        # The fixture fails the last pin, the Core repository.
        self.behave(existing=passed(Scenario.EXISTING), remote=failed(Scenario.REMOTE))
        result = self.run_all()
        self.assertFalse(result.passed)
        self.assertEqual(
            self.verified(result),
            {".github": SCENARIOS, "opentlv": (Scenario.EXISTING,)},
        )

    def test_rejected_evidence_verifies_nothing(self) -> None:
        self.behave(existing=(0, None), remote=(0, None))
        result = self.run_all()
        self.assertFalse(result.passed)
        self.assertEqual(self.verified(result), {".github": (), "opentlv": ()})
        self.assertEqual(
            result.coverage[0].summary,
            "incomplete: verified in no scenario; no runtime contract, so "
            "nothing from it is ever run",
        )

    def test_unresolved_pins_have_no_coverage(self) -> None:
        self.assertEqual(repository_coverage(None, []), ((), []))
        break_submodules(self.root)
        result = self.run_all()
        self.assertFalse(result.passed)
        self.assertEqual(result.coverage, ())

    def test_unclassified_repository_fails_closed(self) -> None:
        pins = (*PINS, ("other", "github.com/OpenTLV/other", "4" * 40))
        results = [
            result(scenario, make_report(scenario.value, pins=pins))
            for scenario in SCENARIOS
        ]
        coverage, problems = repository_coverage(pins, results)
        self.assertEqual(
            problems,
            [
                "github.com/OpenTLV/other has no runtime contract in "
                "scripts/opentlv_workspace/coverage.py, so its coverage cannot be "
                "stated; classify it in the pull request that adds its submodule"
            ],
        )
        other = coverage[2]
        self.assertIsNone(other.contract)
        self.assertEqual(other.verified, SCENARIOS)
        self.assertFalse(other.complete)
        self.assertEqual(
            other.summary,
            "checkout-only: verified in existing and remote; no known runtime contract",
        )
        # Even without the problem, the result cannot pass.
        self.assertFalse(FullResult(tuple(results), (), coverage).passed)

    def test_only_a_verified_entry_at_the_pin_counts(self) -> None:
        # A failed report is accepted as evidence, but an entry that claims
        # verified without the pinned revision or every check is not.
        tampered = []
        for change in (
            lambda entry: entry["actual"].update(revision=OTHER_REVISION),
            lambda entry: entry["actual"].update(repository="github.com/Fork/.github"),
            lambda entry: entry["checks"].update(origin="not-run"),
            lambda entry: entry.update(status="failed"),
        ):
            report = make_report("existing", status="failed")
            change(report["repositories"][0])
            tampered.append(report)
        for report in tampered:
            with self.subTest(entry=report["repositories"][0]):
                coverage, _ = repository_coverage(
                    PINS, [result(Scenario.EXISTING, report)]
                )
                self.assertEqual(coverage[0].verified, ())

    def test_passed_result_needs_complete_coverage(self) -> None:
        result = self.run_all()
        self.assertTrue(result.passed)
        self.assertFalse(FullResult(result.scenarios, (), ()).passed)
        partial = RepositoryCoverage(
            *PINS[0], RuntimeContract.NONE, (Scenario.EXISTING,)
        )
        self.assertFalse(
            FullResult(result.scenarios, (), (partial, result.coverage[1])).passed
        )

    def test_core_summary_claims_runtime_coverage_only_from_a_passed_smoke(
        self,
    ) -> None:
        expected = {
            SmokeOutcome.NOT_REQUESTED: (
                "checkout-only: verified in existing and remote; no runtime "
                "coverage, because the Core smoke was not requested"
            ),
            SmokeOutcome.PASSED: (
                "runtime: verified in existing and remote; the Core smoke passed"
            ),
            SmokeOutcome.FAILED: (
                "checkout-only: verified in existing and remote; no runtime "
                "coverage, because the Core smoke failed"
            ),
            SmokeOutcome.UNAVAILABLE: (
                "checkout-only: verified in existing and remote; no runtime "
                "coverage, because the Core smoke was unavailable"
            ),
            SmokeOutcome.REJECTED: (
                "checkout-only: verified in existing and remote; no runtime "
                "coverage, because the evidence of the Core smoke was rejected"
            ),
        }
        for outcome, summary in expected.items():
            with self.subTest(smoke=outcome):
                core = RepositoryCoverage(
                    *PINS[1], RuntimeContract.CORE_SMOKE, SCENARIOS, outcome
                )
                self.assertEqual(core.summary, summary)
        self.assertEqual(
            RepositoryCoverage(
                *PINS[1], RuntimeContract.CORE_SMOKE, SCENARIOS
            ).classification,
            CoverageClass.CHECKOUT_ONLY,
        )

    def test_a_passed_smoke_never_covers_an_unverified_checkout(self) -> None:
        core = RepositoryCoverage(
            *PINS[1],
            RuntimeContract.CORE_SMOKE,
            (Scenario.REMOTE,),
            SmokeOutcome.PASSED,
        )
        self.assertIs(core.classification, CoverageClass.INCOMPLETE)
        self.assertTrue(core.summary.startswith("incomplete: verified in remote "))

    def test_a_passed_smoke_never_covers_a_repository_without_its_contract(
        self,
    ) -> None:
        community = RepositoryCoverage(
            *PINS[0], RuntimeContract.NONE, SCENARIOS, SmokeOutcome.PASSED
        )
        self.assertIs(community.classification, CoverageClass.CHECKOUT_ONLY)


class CheckCommandTest(unittest.TestCase):
    def test_uses_this_interpreter_and_forwards_bytecode_setting(self) -> None:
        root, report = Path("host"), Path("report.json")
        for flag, prefix in ((False, []), (True, ["-B"])):
            with self.subTest(dont_write_bytecode=flag):
                with mock.patch.object(
                    sys, "flags", SimpleNamespace(dont_write_bytecode=flag)
                ):
                    command = check_command(Scenario.REMOTE, root, report)
                self.assertEqual(
                    command,
                    [
                        sys.executable,
                        *prefix,
                        str(full_integration.CHECK_SCRIPT),
                        "remote",
                        "--root",
                        "host",
                        "--transport",
                        "https",
                        "--report",
                        "report.json",
                    ],
                )

    def test_check_script_is_the_pinned_integration_check(self) -> None:
        self.assertEqual(full_integration.CHECK_SCRIPT.name, "check_integration.py")
        self.assertTrue(full_integration.CHECK_SCRIPT.is_file())

    def test_smoke_command_writes_into_the_core_smoke_directory(self) -> None:
        with mock.patch.object(sys, "flags", SimpleNamespace(dont_write_bytecode=True)):
            command = smoke_command(
                Scenario.EXISTING,
                Path("host"),
                Path("out"),
                Transport.SSH,
                git=Path("git"),
                cmake=Path("cmake"),
            )
        self.assertEqual(
            command,
            [
                sys.executable,
                "-B",
                str(full_integration.SMOKE_SCRIPT),
                "existing",
                "--root",
                "host",
                "--transport",
                "ssh",
                "--output",
                str(Path("out") / "core-smoke"),
                "--git",
                "git",
                "--cmake",
                "cmake",
            ],
        )
        self.assertEqual(full_integration.SMOKE_SCRIPT.name, "run_core_smoke.py")
        self.assertTrue(full_integration.SMOKE_SCRIPT.is_file())


class RunSmokeTest(FakeCheckTest):
    def smoke_result(self) -> SmokeResult:
        return run_smoke(
            Scenario.REMOTE,
            self.root,
            self.output,
            PINS,
            Transport.SSH,
            script=self.script,
        )

    def test_fixture_reports_follow_the_documented_format(self) -> None:
        for status in ("passed", "failed", "unavailable"):
            with self.subTest(status=status):
                report = make_smoke_report(status=status)
                self.assertEqual(smoke_report_violations(report), [])
                self.assertEqual(
                    smoke_problems(report, Scenario.REMOTE, SMOKE_EXITS[status], PINS),
                    [],
                )

    def test_smoke_is_not_run_unless_requested(self) -> None:
        result = self.run_all()
        self.assertTrue(result.passed)
        self.assertIsNone(result.smoke)
        self.assertIs(result.smoke_outcome, SmokeOutcome.NOT_REQUESTED)
        self.assertEqual(len(self.calls()), 2)
        self.assertEqual(
            [item.classification for item in result.coverage],
            [CoverageClass.CHECKOUT_ONLY, CoverageClass.CHECKOUT_ONLY],
        )

    def test_passed_smoke_gives_core_runtime_coverage(self) -> None:
        announced: list[Scenario] = []
        cmake = self.base / "bin" / "cmake"
        result = self.run_all(
            core_smoke=Scenario.REMOTE, cmake=cmake, announce_smoke=announced.append
        )
        self.assertTrue(result.passed, result.problems)
        self.assertEqual(announced, [Scenario.REMOTE])
        assert result.smoke is not None
        self.assertIs(result.smoke.outcome, SmokeOutcome.PASSED)
        self.assertEqual(
            result.smoke.report_path, self.output / "core-smoke" / "report.json"
        )
        self.assertIsNotNone(result.smoke.duration)
        self.assertIsNotNone(result.duration)
        self.assertEqual(
            [item.classification for item in result.coverage],
            [CoverageClass.CHECKOUT_ONLY, CoverageClass.RUNTIME],
        )
        # The smoke runs last, with its own output directory and CMake.
        last = self.calls()[-1]
        self.assertEqual(last[0], "remote")
        self.assertEqual(
            last[last.index("--output") + 1], str(self.output / "core-smoke")
        )
        self.assertEqual(last[last.index("--cmake") + 1], str(cmake))

    def test_smoke_runs_after_failed_scenarios(self) -> None:
        self.behave(existing=failed(Scenario.EXISTING), remote=(0, None))
        result = self.run_all(core_smoke=Scenario.EXISTING)
        self.assertFalse(result.passed)
        self.assertEqual(len(self.calls()), 3)
        self.assertIs(result.smoke_outcome, SmokeOutcome.REJECTED)
        assert result.smoke is not None
        # The fake smoke reports the remote scenario.
        self.assertIn(
            "records the 'remote' scenario, not 'existing'", result.smoke.problems
        )

    def test_unsuccessful_smoke_fails_the_run_without_runtime_coverage(self) -> None:
        for status, outcome in (
            ("failed", SmokeOutcome.FAILED),
            ("unavailable", SmokeOutcome.UNAVAILABLE),
        ):
            with self.subTest(status=status):
                self.behave(
                    existing=passed(Scenario.EXISTING),
                    remote=passed(Scenario.REMOTE),
                    smoke=smoke(status),
                )
                result = self.run_all(core_smoke=Scenario.REMOTE)
                self.assertFalse(result.passed)
                self.assertIs(result.smoke_outcome, outcome)
                self.assertEqual(result.problems, ())
                self.assertEqual(
                    [item.classification for item in result.coverage],
                    [CoverageClass.CHECKOUT_ONLY, CoverageClass.CHECKOUT_ONLY],
                )

    def test_missing_smoke_report_is_rejected(self) -> None:
        for status in (0, 1, 3):
            with self.subTest(status=status):
                self.behave(smoke=(status, None))
                result = self.smoke_result()
                self.assertIs(result.outcome, SmokeOutcome.REJECTED)
                self.assertEqual(
                    result.problems,
                    (f"no report was written; the smoke exited with status {status}",),
                )

    def test_an_earlier_smoke_report_is_removed_before_the_smoke(self) -> None:
        path = self.output / "core-smoke" / "report.json"
        path.parent.mkdir(parents=True)
        write_text(path, json.dumps(make_smoke_report()))
        self.behave(smoke=(0, None))
        result = self.smoke_result()
        self.assertIs(result.outcome, SmokeOutcome.REJECTED)
        self.assertFalse(path.exists())

    def test_an_earlier_smoke_report_that_cannot_be_removed_stops_the_smoke(
        self,
    ) -> None:
        (self.output / "core-smoke" / "report.json").mkdir(parents=True)
        result = self.smoke_result()
        self.assertIs(result.outcome, SmokeOutcome.REJECTED)
        self.assertIsNone(result.returncode)
        self.assertEqual(
            len(result.problems), 1, "the report of an earlier run cannot be removed"
        )
        self.assertIn("the smoke was not run", result.problems[0])
        self.assertEqual(self.calls(), [])

    def test_unreadable_smoke_report_is_rejected(self) -> None:
        self.behave(smoke=(0, "{"))
        result = self.smoke_result()
        self.assertEqual(
            result.problems,
            ("the report is not UTF-8 encoded JSON; the smoke exited with status 0",),
        )

    def test_smoke_of_another_workspace_revision_is_stale(self) -> None:
        self.behave(
            existing=passed(Scenario.EXISTING),
            remote=passed(Scenario.REMOTE),
            smoke=smoke(workspace_revision=OTHER_REVISION),
        )
        result = self.run_all(core_smoke=Scenario.REMOTE)
        self.assertFalse(result.passed)
        self.assertEqual(
            result.problems,
            (
                f"the Core smoke records the workspace revision {OTHER_REVISION}, "
                f"but the scenarios record {WORKSPACE_REVISION}",
            ),
        )


class SmokeProblemsTest(unittest.TestCase):
    def problems(
        self,
        report: dict[str, Any],
        status: int | None = None,
        pins: Any = PINS,
    ) -> list[str]:
        if status is None:
            status = SMOKE_EXITS[report["status"]]
        return smoke_problems(report, Scenario.REMOTE, status, pins)

    def test_other_formats_and_versions_are_rejected(self) -> None:
        for change in (
            {"schema": "opentlv-integration-provenance"},
            {"schema_version": 1},
            {"schema_version": True},
            {"schema_version": "2"},
        ):
            with self.subTest(change=change):
                report = {**make_smoke_report(), **change}
                self.assertEqual(
                    self.problems(report),
                    ["is not an opentlv-core-smoke report of version 2"],
                )
        self.assertEqual(
            self.problems(make_report("remote"), status=0),
            ["is not an opentlv-core-smoke report of version 2"],
        )

    def test_malformed_reports_are_rejected(self) -> None:
        def change(path: tuple[object, ...], value: object) -> dict[str, Any]:
            report = make_smoke_report()
            target: Any = report
            for key in path[:-1]:
                target = target[key]
            if value is KeyError:
                del target[path[-1]]
            else:
                target[path[-1]] = value
            return report

        for path, value, expected in (
            (("status",), None, "status is not a string"),
            (("scenario",), 1, "scenario is not a string"),
            (("workspace",), [], "workspace is not an object"),
            (("workspace", "revision"), "HEAD", "workspace.revision"),
            (("repository",), "opentlv", "repository is not an object"),
            (("repository", "checks", "origin"), "skipped", "repository.checks"),
            (("repository", "actual", "revision"), "HEAD", "repository.actual"),
            (("steps",), [], "steps is not a list of the 7 steps"),
            (("steps", 0, "name"), "build", "steps[0] is not the configure step"),
            (("steps", 1, "outcome"), "ok", "steps[1].outcome"),
            (("steps", 2, "exit_status"), "0", "steps[2].exit_status"),
            (("steps", 2, "exit_status"), True, "steps[2].exit_status"),
            (("source_unchanged",), "yes", "source_unchanged"),
            (("source_unchanged",), KeyError, "source_unchanged"),
            (("problems",), {}, "problems is not a list"),
            (("problems",), [{"message": "x"}], "problems[0] is not a source"),
        ):
            with self.subTest(path=path, value=value):
                problems = self.problems(change(path, value), status=0)
                self.assertEqual(len(problems), 1, problems)
                self.assertTrue(problems[0].startswith("is malformed: "), problems)
                self.assertIn(expected, problems[0])

    def test_exit_status_must_match_the_report(self) -> None:
        for status, report, expected in (
            (0, "failed", "says failed, but the smoke exited with status 0"),
            (1, "passed", "says passed, but the smoke exited with status 1"),
            (3, "failed", "says failed, but the smoke exited with status 3"),
            (0, "unavailable", "says unavailable, but the smoke exited with status 0"),
            (1, "unavailable", "says unavailable, but the smoke exited with status 1"),
            (2, "failed", "the smoke exited with the unexpected status 2"),
            (-9, "failed", "the smoke exited with the unexpected status -9"),
        ):
            with self.subTest(status=status, report=report):
                self.assertIn(
                    expected,
                    self.problems(make_smoke_report(status=report), status=status),
                )

    def test_report_of_another_scenario_is_rejected(self) -> None:
        self.assertEqual(
            self.problems(make_smoke_report("existing")),
            ["records the 'existing' scenario, not 'remote'"],
        )

    def test_unknown_status_is_rejected(self) -> None:
        report = make_smoke_report(status="failed")
        report["status"] = "skipped"
        self.assertEqual(
            self.problems(report, status=1),
            [
                "says skipped, but the smoke exited with status 1",
                "has the unknown status 'skipped'",
            ],
        )

    def test_passed_report_must_show_verified_evidence_and_every_step(self) -> None:
        def passed_report(change: Any) -> dict[str, Any]:
            report = make_smoke_report()
            change(report)
            return report

        for change, expected in (
            (
                lambda r: r["workspace"].update(status="failed"),
                "says passed, but the workspace is failed",
            ),
            (
                lambda r: r["workspace"].update(revision=None),
                "says passed, but records no workspace revision",
            ),
            (
                lambda r: r["workspace"]["checks"].update(revision="not-run"),
                "says passed, but the revision check of the workspace is not-run",
            ),
            (
                lambda r: r.update(repository=None),
                "says passed, but records no Core checkout",
            ),
            (
                lambda r: r["repository"].update(status="failed"),
                "says passed, but opentlv is failed",
            ),
            (
                lambda r: r["repository"]["actual"].update(revision=OTHER_REVISION),
                "says passed, but the actual repository or revision of opentlv is "
                "not the pinned one",
            ),
            (
                lambda r: r["steps"][6].update(outcome="not-run"),
                "says passed, but the examples-output step is not-run",
            ),
            (
                lambda r: r.update(source_unchanged=False),
                "says passed, but does not record the Core checkout as unchanged",
            ),
            (
                lambda r: r["problems"].append(
                    {"source": "core smoke", "location": None, "message": "x"}
                ),
                "says passed, but lists 1 problem(s)",
            ),
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, self.problems(passed_report(change), status=0))

    def test_unavailable_report_must_show_verified_evidence_and_no_step(self) -> None:
        def unavailable(change: Any) -> dict[str, Any]:
            report = make_smoke_report(status="unavailable")
            change(report)
            return report

        for change, expected in (
            (
                lambda r: r["repository"].update(status="not-checked"),
                "says unavailable, but opentlv is not-checked",
            ),
            (
                lambda r: r["steps"][0].update(outcome="passed"),
                "says unavailable, but ran configure",
            ),
            (
                lambda r: r.update(source_unchanged=True),
                "says unavailable, but records whether the Core checkout changed",
            ),
            (
                lambda r: r["problems"].append(
                    {"source": "host checkout", "location": None, "message": "x"}
                ),
                "says unavailable, but does not list the unusable CMake as its "
                "only problem",
            ),
            (
                lambda r: r.update(problems=[]),
                "says unavailable, but does not list the unusable CMake as its "
                "only problem",
            ),
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, self.problems(unavailable(change), status=3))

    def test_failed_report_must_list_a_problem(self) -> None:
        report = make_smoke_report(status="failed")
        report["problems"] = []
        self.assertEqual(self.problems(report), ["says failed, but lists no problem"])
        # A failed smoke may record neither a workspace revision nor Core.
        report = make_smoke_report(status="failed", workspace_revision=None)
        report["repository"] = None
        self.assertEqual(self.problems(report), [])

    def test_core_checkout_must_be_the_core_pin(self) -> None:
        for pin in (
            ("opentlv", "github.com/OpenTLV/opentlv", OTHER_REVISION),
            ("core", "github.com/OpenTLV/opentlv", PINS[1][2]),
            ("opentlv", "github.com/Fork/opentlv", PINS[1][2]),
        ):
            for status in ("passed", "failed", "unavailable"):
                with self.subTest(pin=pin, status=status):
                    self.assertIn(
                        "expects another Core repository or revision than the Gitlinks",
                        self.problems(make_smoke_report(status=status, pin=pin)),
                    )

    def test_gitlinks_without_core_accepts_no_core_checkout(self) -> None:
        self.assertEqual(
            self.problems(make_smoke_report(status="failed"), pins=PINS[:1]),
            [
                "builds github.com/OpenTLV/opentlv, but the Gitlinks pin no "
                "github.com/OpenTLV/opentlv"
            ],
        )

    def test_unknown_pins_reject_passed_and_unavailable_reports_only(self) -> None:
        for status in ("passed", "unavailable"):
            with self.subTest(status=status):
                self.assertEqual(
                    self.problems(make_smoke_report(status=status), pins=None),
                    [
                        f"says {status}, but the pinned repositories of the host "
                        "checkout cannot be resolved"
                    ],
                )
        self.assertEqual(
            self.problems(make_smoke_report(status="failed"), pins=None), []
        )

    def test_outcome_follows_the_report_and_evidence(self) -> None:
        path = Path("report.json")
        for status in ("passed", "failed", "unavailable"):
            report = make_smoke_report(status=status)
            result = SmokeResult(Scenario.REMOTE, path, SMOKE_EXITS[status], report)
            self.assertEqual(result.outcome.value, status)
        report = make_smoke_report()
        self.assertIs(
            SmokeResult(Scenario.REMOTE, path, 0, report, ("bad",)).outcome,
            SmokeOutcome.REJECTED,
        )
        self.assertIs(
            SmokeResult(Scenario.REMOTE, path, 0, None).outcome, SmokeOutcome.REJECTED
        )


class CompareSmokeTest(unittest.TestCase):
    def scenario(
        self, scenario: Scenario, revision: str | None, *problems: str
    ) -> ScenarioResult:
        report = make_report(scenario.value, workspace_revision=revision)
        return ScenarioResult(scenario, Path("r.json"), 0, report, problems)

    def smoke_result(self, revision: str | None, *problems: str) -> SmokeResult:
        report = make_smoke_report(status="failed", workspace_revision=revision)
        return SmokeResult(Scenario.REMOTE, Path("s.json"), 1, report, problems)

    def test_matching_revisions_agree(self) -> None:
        scenarios = [self.scenario(item, WORKSPACE_REVISION) for item in SCENARIOS]
        self.assertEqual(
            compare_smoke(scenarios, self.smoke_result(WORKSPACE_REVISION)), []
        )
        self.assertEqual(compare_smoke(scenarios, None), [])

    def test_another_revision_is_a_problem(self) -> None:
        scenarios = [self.scenario(item, WORKSPACE_REVISION) for item in SCENARIOS]
        self.assertEqual(
            compare_smoke(scenarios, self.smoke_result(None)),
            [
                "the Core smoke records the workspace revision none, but the "
                f"scenarios record {WORKSPACE_REVISION}"
            ],
        )

    def test_rejected_evidence_is_not_compared(self) -> None:
        scenarios = [
            self.scenario(Scenario.EXISTING, OTHER_REVISION, "bad"),
            self.scenario(Scenario.REMOTE, OTHER_REVISION, "bad"),
        ]
        self.assertEqual(
            compare_smoke(scenarios, self.smoke_result(WORKSPACE_REVISION)), []
        )
        accepted = [self.scenario(item, OTHER_REVISION) for item in SCENARIOS]
        self.assertEqual(
            compare_smoke(accepted, self.smoke_result(WORKSPACE_REVISION, "bad")), []
        )

    def test_passed_result_needs_a_passed_smoke(self) -> None:
        scenarios = tuple(
            ScenarioResult(item, Path("r.json"), 0, make_report(item.value))
            for item in SCENARIOS
        )
        coverage, _ = repository_coverage(PINS, scenarios)
        self.assertTrue(FullResult(scenarios, (), coverage).passed)
        for status in ("failed", "unavailable"):
            smoke_result = SmokeResult(
                Scenario.REMOTE,
                Path("s.json"),
                SMOKE_EXITS[status],
                make_smoke_report(status=status),
            )
            with self.subTest(status=status):
                self.assertFalse(
                    FullResult(scenarios, (), coverage, smoke_result).passed
                )


if __name__ == "__main__":
    unittest.main()
