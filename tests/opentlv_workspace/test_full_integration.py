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
    FullResult,
    RepositoryCoverage,
    ScenarioOutcome,
    ScenarioResult,
    check_command,
    compare_scenarios,
    read_pins,
    read_report,
    report_problems,
    repository_coverage,
    run_full_integration,
    run_scenario,
)
from opentlv_workspace.remotes import Transport
from opentlv_workspace.selection import Scenario
from tests.support import (
    VALID_PINS,
    make_host,
    manifest_text,
    report_violations,
    write_text,
)

WORKSPACE_REVISION = "a" * 40
OTHER_REVISION = "b" * 40
PINS = (
    (".github", "github.com/OpenTLV/.github", "1" * 40),
    ("opentlv", "github.com/OpenTLV/opentlv", "2" * 40),
)
WORKSPACE_CHECKS = ("checkout", "revision", "hidden-changes", "clean-work-tree")
REPOSITORY_CHECKS = (
    "checkout",
    "origin",
    "revision",
    "hidden-changes",
    "clean-work-tree",
)

# Stands in for scripts/check_integration.py. It logs its arguments, writes
# the report text that behavior.json gives for its scenario, if any, and
# exits with the status given there.
FAKE_CHECK = """import json
import sys
from pathlib import Path

here = Path(__file__).parent
args = sys.argv[1:]
with open(here / "calls.log", "a", encoding="utf-8") as log:
    log.write(json.dumps(args) + "\\n")
behavior = json.loads((here / "behavior.json").read_text(encoding="utf-8"))
plan = behavior[args[0]]
if plan["text"] is not None:
    report = Path(args[args.index("--report") + 1])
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
        "schema_version": 1,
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


def passed(scenario: Scenario) -> tuple[int, dict[str, Any]]:
    return 0, make_report(scenario.value)


def failed(scenario: Scenario) -> tuple[int, dict[str, Any]]:
    return 1, make_report(scenario.value, status="failed")


class FakeCheckTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.script = self.base / "check" / "check_integration.py"
        self.script.parent.mkdir()
        write_text(self.script, FAKE_CHECK)
        # The inventory and manifest of make_host() pin PINS.
        self.root = make_host(self.base)
        self.output = self.base / "output"
        self.behave(sibling=passed(Scenario.SIBLING), remote=passed(Scenario.REMOTE))

    def behave(self, **plans: tuple[int, object]) -> None:
        """Set the exit status and report of the fake check per scenario.

        A report is a JSON object, raw text, or ``None`` for no report.
        """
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
            self.root, self.output, Transport.SSH, script=self.script, **options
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
                (Scenario.SIBLING, ScenarioOutcome.PASSED, 0),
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
        self.behave(sibling=failed(Scenario.SIBLING), remote=passed(Scenario.REMOTE))
        result = self.run_all()
        self.assertFalse(result.passed)
        self.assertEqual(
            [item.outcome for item in result.scenarios],
            [ScenarioOutcome.FAILED, ScenarioOutcome.PASSED],
        )
        self.assertEqual(result.problems, ())
        self.assertEqual(len(self.calls()), 2)
        # The evidence of the failure is kept.
        sibling = json.loads((self.output / "sibling.json").read_text("utf-8"))
        self.assertEqual(sibling["status"], "failed")

    def test_both_scenarios_can_fail(self) -> None:
        self.behave(sibling=failed(Scenario.SIBLING), remote=failed(Scenario.REMOTE))
        result = self.run_all()
        self.assertFalse(result.passed)
        self.assertEqual(
            [item.outcome for item in result.scenarios],
            [ScenarioOutcome.FAILED, ScenarioOutcome.FAILED],
        )

    def test_rejected_evidence_fails_the_run(self) -> None:
        self.behave(sibling=passed(Scenario.SIBLING), remote=(0, None))
        result = self.run_all()
        self.assertFalse(result.passed)
        self.assertEqual(
            [item.outcome for item in result.scenarios],
            [ScenarioOutcome.PASSED, ScenarioOutcome.REJECTED],
        )

    def test_reports_with_different_workspace_revisions_fail_the_run(self) -> None:
        remote = make_report("remote", workspace_revision=OTHER_REVISION)
        self.behave(sibling=passed(Scenario.SIBLING), remote=(0, remote))
        result = self.run_all()
        self.assertFalse(result.passed)
        self.assertEqual(
            result.problems,
            (
                f"the scenarios record different workspace revisions (sibling "
                f"{WORKSPACE_REVISION}, remote {OTHER_REVISION})",
            ),
        )

    def test_matching_reports_that_miss_a_pinned_repository_fail(self) -> None:
        # Both reports agree with each other, but not with the manifest.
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
                        item, "does not list opentlv, which integration.toml pins"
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
                "expects another repository or revision than integration.toml "
                "for opentlv",
            )

    def test_pins_that_cannot_be_resolved_fail_the_run(self) -> None:
        pins = [dict(item) for item in VALID_PINS]
        pins[1]["revision"] = "main"
        write_text(self.root / "integration.toml", manifest_text(pins))
        result = self.run_all()
        self.assertFalse(result.passed)
        self.assertTrue(result.problems)
        self.assertTrue(
            all(
                problem.startswith(
                    "the pinned repositories cannot be resolved, so no report can "
                    "pass: integration.toml: "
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
                self.behave(sibling=(status, None))
                result = self.run_one(Scenario.SIBLING)
                self.assert_rejected(
                    result,
                    "no report was written",
                    f"the check exited with status {status}",
                )
                self.assertIsNone(result.report)
                self.assertEqual(result.returncode, status)

    def test_an_earlier_report_is_removed_before_the_check(self) -> None:
        path = self.output / "sibling.json"
        path.parent.mkdir(parents=True)
        write_text(path, json.dumps(make_report("sibling")))
        self.behave(sibling=(0, None))
        result = self.run_one(Scenario.SIBLING)
        self.assert_rejected(result, "no report was written")
        self.assertFalse(path.exists())

    def test_an_earlier_report_that_cannot_be_removed_stops_the_scenario(
        self,
    ) -> None:
        path = self.output / "sibling.json"
        path.mkdir(parents=True)
        result = self.run_one(Scenario.SIBLING)
        self.assert_rejected(
            result,
            f"{path}: the report of an earlier run cannot be removed",
            "the scenario was not run",
        )
        self.assertIsNone(result.returncode)
        self.assertEqual(self.calls(), [])

    def test_a_check_that_cannot_start_is_rejected(self) -> None:
        with mock.patch.object(
            full_integration.subprocess,
            "run",
            side_effect=FileNotFoundError(2, "No such file or directory"),
        ):
            result = self.run_one(Scenario.REMOTE)
        self.assert_rejected(
            result, "the check cannot be started: No such file or directory"
        )
        self.assertIsNone(result.returncode)

    def test_unreadable_reports_are_rejected(self) -> None:
        for text, expected in (
            ("{", "is not UTF-8 encoded JSON"),
            ("[]", "is not a JSON object"),
            ("null", "is not a JSON object"),
        ):
            with self.subTest(text=text):
                self.behave(sibling=(0, text))
                self.assert_rejected(self.run_one(Scenario.SIBLING), expected)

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
                make_report("sibling", status="failed"),
                "says failed, but the check exited with status 0",
            ),
            (
                1,
                make_report("sibling"),
                "says passed, but the check exited with status 1",
            ),
            (2, make_report("sibling", status="failed"), "unexpected status 2"),
            (-9, make_report("sibling", status="failed"), "unexpected status -9"),
        ):
            with self.subTest(status=status):
                result = ScenarioResult(
                    Scenario.SIBLING,
                    self.output / "sibling.json",
                    status,
                    report,
                    tuple(report_problems(report, Scenario.SIBLING, status, PINS)),
                )
                self.assert_rejected(result, expected)

    def test_unexpected_exit_status_of_the_check_is_rejected(self) -> None:
        self.behave(sibling=(3, make_report("sibling", status="failed")))
        result = self.run_one(Scenario.SIBLING)
        self.assert_rejected(result, "unexpected status 3")
        self.assertEqual(result.returncode, 3)


class ReportProblemsTest(unittest.TestCase):
    def problems(
        self, report: dict[str, Any], *, status: int | None = None
    ) -> list[str]:
        if status is None:
            status = 0 if report.get("status") == "passed" else 1
        return report_problems(report, Scenario.SIBLING, status, PINS)

    def test_documented_reports_are_accepted(self) -> None:
        self.assertEqual(self.problems(make_report("sibling")), [])
        self.assertEqual(self.problems(make_report("sibling", status="failed")), [])

    def test_failed_report_without_a_workspace_revision_is_accepted(self) -> None:
        report = make_report("sibling", status="failed", workspace_revision=None)
        self.assertEqual(self.problems(report), [])

    def test_other_formats_and_versions_are_rejected(self) -> None:
        for key, value in (
            ("schema", "other"),
            ("schema_version", 2),
            ("schema_version", True),
            ("schema_version", "1"),
        ):
            with self.subTest(key=key, value=value):
                report = make_report("sibling")
                report[key] = value
                self.assertEqual(
                    self.problems(report),
                    ["is not an opentlv-integration-provenance report of version 1"],
                )
        report = make_report("sibling")
        del report["schema"]
        self.assertEqual(len(self.problems(report)), 1)

    def test_malformed_reports_are_rejected(self) -> None:
        def change(path: tuple[object, ...], value: object) -> dict[str, Any]:
            report = make_report("sibling")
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
            ["records the 'remote' scenario, not 'sibling'"],
        )

    def test_unknown_status_is_rejected(self) -> None:
        report = make_report("sibling")
        report["status"] = "skipped"
        self.assertIn(
            "has the unknown status 'skipped'", self.problems(report, status=0)
        )

    def test_passed_report_must_show_every_check_passed(self) -> None:
        def passed_report(**changes: Any) -> dict[str, Any]:
            report = make_report("sibling", status="failed")
            report["status"] = "passed"
            report.update(changes)
            return report

        report = passed_report()
        self.assertIn("says passed, but opentlv is failed", self.problems(report))
        self.assertIn("says passed, but lists 1 problem(s)", self.problems(report))

        report = make_report("sibling")
        report["repositories"][1]["actual"]["repository"] = "github.com/Fork/opentlv"
        self.assertEqual(
            self.problems(report),
            [
                "says passed, but the actual repository or revision of opentlv "
                "is not the pinned one"
            ],
        )

        report = make_report("sibling")
        report["workspace"]["status"] = "not-checked"
        self.assertEqual(
            self.problems(report), ["says passed, but the workspace is not-checked"]
        )

        report = make_report("sibling", workspace_revision=None)
        self.assertEqual(
            self.problems(report), ["says passed, but records no workspace revision"]
        )

        report = make_report("sibling", pins=())
        self.assertEqual(
            self.problems(report),
            [
                "says passed, but lists no pinned repository",
                "does not list .github, opentlv, which integration.toml pins",
            ],
        )

    def test_passed_report_with_a_failed_check_is_rejected(self) -> None:
        # The status of each entry says verified, but a check failed.
        report = make_report("sibling")
        report["repositories"][1]["checks"]["origin"] = "failed"
        self.assertEqual(
            self.problems(report),
            ["says passed, but the origin check of opentlv is failed"],
        )
        report = make_report("sibling")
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
                ["does not list .github, which integration.toml pins"],
            ),
            (
                "extra",
                extra,
                "passed",
                ["lists other, which integration.toml does not pin"],
            ),
            (
                "other repository",
                (PINS[0], (PINS[1][0], "github.com/Fork/opentlv", PINS[1][2])),
                "passed",
                [
                    "expects another repository or revision than integration.toml "
                    "for opentlv"
                ],
            ),
            (
                "order",
                (PINS[1], PINS[0]),
                "passed",
                [
                    "does not list the repositories of integration.toml once "
                    "each, in inventory order"
                ],
            ),
            (
                "twice",
                (*PINS, PINS[1]),
                "failed",
                [
                    "does not list the repositories of integration.toml once "
                    "each, in inventory order"
                ],
            ),
            (
                "failed, missing",
                PINS[:1],
                "failed",
                ["does not list opentlv, which integration.toml pins"],
            ),
        ):
            with self.subTest(name):
                report = make_report("sibling", status=status, pins=pins)
                self.assertEqual(self.problems(report), expected)

    def test_failed_report_without_repositories_is_accepted(self) -> None:
        # The check lists no repository when it cannot resolve its plan.
        report = make_report("sibling", status="failed")
        report["repositories"] = []
        report["problems"] = [
            {"source": "git", "location": None, "message": "Git is not installed"}
        ]
        self.assertEqual(self.problems(report), [])

    def test_unknown_pins_reject_passed_reports_only(self) -> None:
        passed_report = make_report("sibling")
        self.assertEqual(
            report_problems(passed_report, Scenario.SIBLING, 0, None),
            [
                "says passed, but the pinned repositories of the host checkout "
                "cannot be resolved"
            ],
        )
        failed_report = make_report("sibling", status="failed")
        self.assertEqual(report_problems(failed_report, Scenario.SIBLING, 1, None), [])

    def test_failed_report_must_list_a_problem(self) -> None:
        report = make_report("sibling", status="failed")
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


class ReadPinsTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = make_host(Path(tmp.name))

    def test_returns_the_pins_in_inventory_order(self) -> None:
        self.assertEqual(read_pins(self.root), (PINS, []))

    def test_invalid_inventory_or_manifest_gives_no_pins(self) -> None:
        for name in ("repositories.toml", "integration.toml"):
            with self.subTest(name=name):
                original = (self.root / name).read_bytes()
                write_text(self.root / name, "version = 1\n")
                pins, problems = read_pins(self.root)
                self.assertIsNone(pins)
                self.assertTrue(problems)
                self.assertTrue(all(name in problem for problem in problems))
                (self.root / name).write_bytes(original)


class CompareScenariosTest(unittest.TestCase):
    def result(
        self, scenario: Scenario, report: dict[str, Any] | None, *problems: str
    ) -> ScenarioResult:
        return ScenarioResult(scenario, Path(f"{scenario}.json"), 0, report, problems)

    def test_rejected_reports_are_not_compared(self) -> None:
        sibling = self.result(Scenario.SIBLING, make_report("sibling"))
        remote = make_report("remote", workspace_revision=OTHER_REVISION)
        self.assertEqual(
            compare_scenarios([sibling, self.result(Scenario.REMOTE, remote, "bad")]),
            [],
        )
        self.assertEqual(
            compare_scenarios([sibling, self.result(Scenario.REMOTE, None, "none")]),
            [],
        )

    def test_failed_reports_are_compared(self) -> None:
        sibling = make_report("sibling", status="failed", workspace_revision=None)
        remote = make_report("remote", status="failed")
        self.assertEqual(
            compare_scenarios(
                [
                    self.result(Scenario.SIBLING, sibling),
                    self.result(Scenario.REMOTE, remote),
                ]
            ),
            [
                "the scenarios record different workspace revisions (sibling none, "
                f"remote {WORKSPACE_REVISION})"
            ],
        )


class RepositoryCoverageTest(FakeCheckTest):
    def result(
        self, scenario: Scenario, report: dict[str, Any] | None, *problems: str
    ) -> ScenarioResult:
        return ScenarioResult(scenario, Path(f"{scenario}.json"), 0, report, problems)

    def verified(self, result: FullResult) -> dict[str, tuple[Scenario, ...]]:
        return {item.directory: item.verified for item in result.coverage}

    def test_community_checkout_failure_blocks_full_integration(self) -> None:
        # The community repository is the first pin; fail it in the sibling
        # scenario only.
        report = make_report("sibling", status="failed", pins=PINS[:1])
        core = make_report("sibling", pins=PINS[1:])["repositories"]
        report["repositories"].extend(core)
        self.behave(sibling=(1, report), remote=passed(Scenario.REMOTE))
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
            "checkout-only, verified in remote only, not in sibling; no runtime "
            "contract, so nothing from it is ever run",
        )

    def test_failed_scenario_verifies_only_the_checkouts_it_passed(self) -> None:
        # The fixture fails the last pin, the Core repository.
        self.behave(sibling=passed(Scenario.SIBLING), remote=failed(Scenario.REMOTE))
        result = self.run_all()
        self.assertFalse(result.passed)
        self.assertEqual(
            self.verified(result),
            {".github": SCENARIOS, "opentlv": (Scenario.SIBLING,)},
        )

    def test_rejected_evidence_verifies_nothing(self) -> None:
        self.behave(sibling=(0, None), remote=(0, None))
        result = self.run_all()
        self.assertFalse(result.passed)
        self.assertEqual(self.verified(result), {".github": (), "opentlv": ()})
        self.assertEqual(
            result.coverage[0].summary,
            "checkout-only, verified in no scenario; no runtime contract, so "
            "nothing from it is ever run",
        )

    def test_unresolved_pins_have_no_coverage(self) -> None:
        self.assertEqual(repository_coverage(None, []), ((), []))
        pins = [dict(item) for item in VALID_PINS]
        pins[0]["revision"] = "main"
        write_text(self.root / "integration.toml", manifest_text(pins))
        result = self.run_all()
        self.assertFalse(result.passed)
        self.assertEqual(result.coverage, ())

    def test_unclassified_repository_fails_closed(self) -> None:
        pins = (*PINS, ("other", "github.com/OpenTLV/other", "4" * 40))
        results = [
            self.result(scenario, make_report(scenario.value, pins=pins))
            for scenario in SCENARIOS
        ]
        coverage, problems = repository_coverage(pins, results)
        self.assertEqual(
            problems,
            [
                "github.com/OpenTLV/other has no runtime contract in "
                "scripts/opentlv_workspace/coverage.py, so its coverage cannot be "
                "stated; classify it in the pull request that adds it to "
                "repositories.toml"
            ],
        )
        other = coverage[2]
        self.assertIsNone(other.contract)
        self.assertEqual(other.verified, SCENARIOS)
        self.assertFalse(other.complete)
        self.assertEqual(
            other.summary,
            "checkout-only, verified in sibling and remote; no known runtime contract",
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
            report = make_report("sibling", status="failed")
            change(report["repositories"][0])
            tampered.append(report)
        for report in tampered:
            with self.subTest(entry=report["repositories"][0]):
                coverage, _ = repository_coverage(
                    PINS, [self.result(Scenario.SIBLING, report)]
                )
                self.assertEqual(coverage[0].verified, ())

    def test_passed_result_needs_complete_coverage(self) -> None:
        result = self.run_all()
        self.assertTrue(result.passed)
        self.assertFalse(FullResult(result.scenarios, (), ()).passed)
        partial = RepositoryCoverage(
            *PINS[0], RuntimeContract.NONE, (Scenario.SIBLING,)
        )
        self.assertFalse(
            FullResult(result.scenarios, (), (partial, result.coverage[1])).passed
        )

    def test_core_summary_never_claims_runtime_coverage(self) -> None:
        core = RepositoryCoverage(*PINS[1], RuntimeContract.CORE_SMOKE, SCENARIOS)
        self.assertEqual(
            core.summary,
            "checkout-only, verified in sibling and remote; runtime coverage only "
            "from a passed Core smoke, which full integration does not run",
        )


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


if __name__ == "__main__":
    unittest.main()
