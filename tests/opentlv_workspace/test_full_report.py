# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Build the aggregated report from full integration runs of fake reports."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from opentlv_workspace.full_integration import (
    FullResult,
    ScenarioResult,
    SmokeResult,
    repository_coverage,
)
from opentlv_workspace.full_report import build_full_report
from opentlv_workspace.provenance import render_report
from opentlv_workspace.remotes import Transport
from opentlv_workspace.selection import Scenario
from tests.opentlv_workspace.test_full_integration import (
    OTHER_REVISION,
    PINS,
    WORKSPACE_REVISION,
    FakeCheckTest,
    failed,
    make_report,
    make_smoke_report,
    passed,
    smoke,
)
from tests.support import break_submodules, full_report_violations, write_text

GITHUB, CORE = (pin[2] for pin in PINS)


class FullReportTest(FakeCheckTest):
    def aggregate(self, **options: Any) -> dict[str, Any]:
        """Run full integration and return its checked aggregated report."""
        result = self.run_all(**options)
        return self.build(result)

    def build(self, result: FullResult) -> dict[str, Any]:
        report = build_full_report(result, self.root, self.output, Transport.SSH)
        self.assertEqual(full_report_violations(report), [])
        text = render_report(report)
        self.assertNotIn(self.base.name, text)
        self.assertEqual(report["status"] == "passed", result.passed)
        return report

    def provenance_run(
        self, name: str, outcome: str, exit_status: int | None, *, written: bool = True
    ) -> dict[str, Any]:
        """Return the documented entry of a provenance run."""
        return {
            "name": name,
            "scope": "checkout-provenance",
            "scenario": name,
            "outcome": outcome,
            "exit_status": exit_status,
            "report": f"{name}.json" if exit_status is not None and written else None,
        }

    def written(
        self, scenario: Scenario, returncode: int, report: dict[str, Any]
    ) -> ScenarioResult:
        """Write ``report`` where the check of ``scenario`` writes it."""
        path = self.output / f"{scenario.value}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        write_text(path, json.dumps(report))
        return ScenarioResult(scenario, path, returncode, report)

    def test_passing_run_without_smoke(self) -> None:
        report = self.aggregate()
        self.assertEqual(report["schema"], "opentlv-full-integration")
        self.assertEqual(report["schema_version"], 2)
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["workspace"], {"revision": WORKSPACE_REVISION})
        self.assertEqual(report["options"], {"transport": "ssh", "core_smoke": None})
        self.assertEqual(list(report["platform"]), ["system", "machine", "python"])
        self.assertEqual(
            report["runs"],
            [
                self.provenance_run("existing", "passed", 0),
                self.provenance_run("remote", "passed", 0),
                {
                    "name": "core-smoke",
                    "scope": "core-runtime",
                    "scenario": None,
                    "outcome": "not-requested",
                    "exit_status": None,
                    "report": None,
                },
            ],
        )
        self.assertEqual(
            report["repositories"],
            [
                {
                    "directory": ".github",
                    "repository": "github.com/OpenTLV/.github",
                    "revision": GITHUB,
                    "actual": {
                        "existing": GITHUB,
                        "remote": GITHUB,
                        "core-smoke": None,
                    },
                    "verified_in": ["existing", "remote"],
                    "contract": "none",
                    "coverage": "checkout-only",
                },
                {
                    "directory": "opentlv",
                    "repository": "github.com/OpenTLV/opentlv",
                    "revision": CORE,
                    "actual": {"existing": CORE, "remote": CORE, "core-smoke": None},
                    "verified_in": ["existing", "remote"],
                    "contract": "core-smoke",
                    "coverage": "checkout-only",
                },
            ],
        )
        durations = report["durations_ms"]
        self.assertEqual(list(durations), ["existing", "remote", "core-smoke", "total"])
        self.assertIsNone(durations["core-smoke"])
        self.assertGreaterEqual(
            durations["total"], durations["existing"] + durations["remote"] - 1
        )
        self.assertEqual(report["problems"], [])

    def test_passed_smoke_gives_core_runtime_coverage(self) -> None:
        report = self.aggregate(core_smoke=Scenario.REMOTE)
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["options"]["core_smoke"], "remote")
        self.assertEqual(
            report["runs"][2],
            {
                "name": "core-smoke",
                "scope": "core-runtime",
                "scenario": "remote",
                "outcome": "passed",
                "exit_status": 0,
                "report": "core-smoke/report.json",
            },
        )
        github, core = report["repositories"]
        self.assertEqual(github["coverage"], "checkout-only")
        self.assertIsNone(github["actual"]["core-smoke"])
        self.assertEqual(core["coverage"], "runtime")
        self.assertEqual(core["actual"]["core-smoke"], CORE)
        self.assertIsInstance(report["durations_ms"]["core-smoke"], int)

    def test_failed_scenario_keeps_its_problems_and_actual_revisions(self) -> None:
        # The fixture fails the last pin, Core, at another commit.
        self.behave(existing=failed(Scenario.EXISTING), remote=passed(Scenario.REMOTE))
        report = self.aggregate()
        self.assertEqual(report["status"], "failed")
        self.assertEqual(
            report["runs"][0], self.provenance_run("existing", "failed", 1)
        )
        core = report["repositories"][1]
        self.assertEqual(
            core["actual"],
            {"existing": OTHER_REVISION, "remote": CORE, "core-smoke": None},
        )
        self.assertEqual(core["verified_in"], ["remote"])
        self.assertEqual(core["coverage"], "incomplete")
        self.assertEqual(
            report["problems"],
            [
                {
                    "run": "existing",
                    "source": "github.com/OpenTLV/opentlv",
                    "location": "<checkouts>/opentlv",
                    "message": f"is at {OTHER_REVISION}, not at the pinned commit",
                }
            ],
        )

    def test_rejected_evidence_is_named_but_never_trusted(self) -> None:
        tampered = make_report("remote")
        tampered["repositories"][1]["actual"]["revision"] = OTHER_REVISION
        self.behave(existing=(0, None), remote=(0, tampered))
        report = self.aggregate()
        self.assertEqual(report["status"], "failed")
        self.assertEqual(
            report["runs"][0],
            self.provenance_run("existing", "rejected", 0, written=False),
        )
        self.assertEqual(
            report["runs"][1], self.provenance_run("remote", "rejected", 0)
        )
        self.assertIsNone(report["workspace"]["revision"])
        for item in report["repositories"]:
            self.assertEqual(
                item["actual"], {"existing": None, "remote": None, "core-smoke": None}
            )
            self.assertEqual(item["coverage"], "incomplete")
        existing, remote = report["problems"]
        self.assertEqual(
            existing,
            {
                "run": "existing",
                "source": "full integration",
                "location": "existing.json",
                "message": "no report was written; the check exited with status 0",
            },
        )
        self.assertEqual(remote["run"], "remote")
        self.assertEqual(remote["location"], "remote.json")
        self.assertIn("says passed, but the actual repository", remote["message"])

    def test_unavailable_smoke_is_never_success(self) -> None:
        self.behave(
            existing=passed(Scenario.EXISTING),
            remote=passed(Scenario.REMOTE),
            smoke=smoke("unavailable"),
        )
        report = self.aggregate(core_smoke=Scenario.REMOTE)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["runs"][2]["outcome"], "unavailable")
        self.assertEqual(report["runs"][2]["exit_status"], 3)
        core = report["repositories"][1]
        self.assertEqual(core["coverage"], "checkout-only")
        self.assertEqual(core["actual"]["core-smoke"], CORE)
        self.assertEqual(
            report["problems"],
            [
                {
                    "run": "core-smoke",
                    "source": "cmake",
                    "location": None,
                    "message": "cmake not found",
                }
            ],
        )

    def test_failed_smoke_keeps_its_problems(self) -> None:
        self.behave(
            existing=passed(Scenario.EXISTING),
            remote=passed(Scenario.REMOTE),
            smoke=smoke("failed"),
        )
        report = self.aggregate(core_smoke=Scenario.EXISTING)
        self.assertEqual(report["status"], "failed")
        # The fake smoke reports the remote scenario, so it is rejected.
        self.assertEqual(report["runs"][2]["outcome"], "rejected")
        self.behave(
            existing=passed(Scenario.EXISTING),
            remote=passed(Scenario.REMOTE),
            smoke=(1, make_smoke_report("existing", status="failed")),
        )
        report = self.aggregate(core_smoke=Scenario.EXISTING)
        self.assertEqual(report["runs"][2]["outcome"], "failed")
        self.assertEqual(report["repositories"][1]["coverage"], "checkout-only")
        self.assertEqual(
            report["problems"],
            [
                {
                    "run": "core-smoke",
                    "source": "core smoke",
                    "location": "build",
                    "message": "cmake failed with exit status 2; see logs/build.log",
                }
            ],
        )

    def test_stale_smoke_clears_the_workspace_revision(self) -> None:
        self.behave(
            existing=passed(Scenario.EXISTING),
            remote=passed(Scenario.REMOTE),
            smoke=smoke(workspace_revision=OTHER_REVISION),
        )
        report = self.aggregate(core_smoke=Scenario.REMOTE)
        self.assertEqual(report["status"], "failed")
        self.assertIsNone(report["workspace"]["revision"])
        self.assertEqual(
            report["problems"],
            [
                {
                    "run": None,
                    "source": "full integration",
                    "location": None,
                    "message": (
                        f"the Core smoke records the workspace revision "
                        f"{OTHER_REVISION}, but the scenarios record "
                        f"{WORKSPACE_REVISION}"
                    ),
                }
            ],
        )

    def test_unresolved_pins_list_no_repository(self) -> None:
        break_submodules(self.root)
        report = self.aggregate()
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["repositories"], [])
        self.assertTrue(
            any(
                item["run"] is None
                and item["message"].startswith(
                    "the pinned repositories cannot be resolved"
                )
                for item in report["problems"]
            )
        )

    def test_a_report_left_by_an_earlier_run_is_never_named(self) -> None:
        # A scenario whose earlier report cannot be removed is not run.
        stale = self.output / "existing.json"
        stale.parent.mkdir(parents=True)
        write_text(stale, "{}\n")
        result = FullResult(
            (
                ScenarioResult(Scenario.EXISTING, stale, None, None, ("not run",)),
                self.written(Scenario.REMOTE, 0, make_report("remote")),
            ),
            (),
            duration=0.5,
        )
        report = self.build(result)
        self.assertEqual(
            report["runs"][0], self.provenance_run("existing", "rejected", None)
        )
        self.assertIsNone(report["durations_ms"]["existing"])
        self.assertEqual(report["durations_ms"]["total"], 500)

    def test_paths_are_redacted(self) -> None:
        home = Path.home()
        message = (
            f"{self.output / 'existing.json'} and {self.root / 'scripts'} and "
            f"{home / 'secret'} and {Path(tempfile.gettempdir()) / 'x'}"
        )
        report_problem = make_report("remote", status="failed")
        report_problem["problems"][0]["location"] = str(self.root)
        scenarios = (
            ScenarioResult(
                Scenario.EXISTING, self.output / "existing.json", 0, None, (message,)
            ),
            self.written(Scenario.REMOTE, 1, report_problem),
        )
        coverage, _ = repository_coverage(PINS, scenarios)
        report = self.build(FullResult(scenarios, (message,), coverage, duration=1.0))
        sep = os.sep
        expected = (
            f"<output>{sep}existing.json and <workspace>{sep}scripts and "
            f"~{sep}secret and <temporary>{sep}x"
        )
        messages = [item["message"] for item in report["problems"]]
        self.assertEqual(messages[0], expected)
        self.assertEqual(messages[-1], expected)
        self.assertEqual(report["problems"][1]["location"], "<workspace>")

    def test_report_paths_come_from_the_validation_only(self) -> None:
        # An unreadable existing report was written; the remote check wrote
        # none. Changing the files after the run changes nothing.
        self.behave(existing=(0, "{"), remote=(0, None))
        result = self.run_all(core_smoke=Scenario.REMOTE)
        before = self.build(result)
        self.assertEqual(
            [run["report"] for run in before["runs"]],
            ["existing.json", None, "core-smoke/report.json"],
        )
        (self.output / "existing.json").unlink()
        (self.output / "core-smoke" / "report.json").unlink()
        write_text(self.output / "remote.json", "{}\n")
        self.assertEqual(self.build(result), before)

    def test_same_evidence_gives_the_same_report_except_durations(self) -> None:
        first = self.aggregate(core_smoke=Scenario.REMOTE)
        second = self.aggregate(core_smoke=Scenario.REMOTE)
        del first["durations_ms"], second["durations_ms"]
        self.assertEqual(render_report(first), render_report(second))

    def test_smoke_result_without_a_run_names_no_report(self) -> None:
        scenarios = tuple(
            self.written(item, 0, make_report(item.value))
            for item in (Scenario.EXISTING, Scenario.REMOTE)
        )
        coverage, _ = repository_coverage(PINS, scenarios)
        smoke_result = SmokeResult(
            Scenario.REMOTE,
            self.output / "core-smoke" / "report.json",
            None,
            None,
            ("x",),
        )
        report = self.build(
            FullResult(scenarios, (), coverage, smoke_result, duration=1.0)
        )
        self.assertEqual(report["runs"][2]["outcome"], "rejected")
        self.assertIsNone(report["runs"][2]["report"])
        self.assertIsNone(report["durations_ms"]["core-smoke"])
        self.assertEqual(
            report["problems"],
            [
                {
                    "run": "core-smoke",
                    "source": "full integration",
                    "location": "core-smoke/report.json",
                    "message": "x",
                }
            ],
        )
