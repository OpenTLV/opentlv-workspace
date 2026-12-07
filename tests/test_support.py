# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Check that the shared Git fixtures are isolated from the contributor."""

from __future__ import annotations

import copy
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests.support import (
    FIXTURE_TIMEOUT_SECONDS,
    SYSTEM_GIT,
    full_report_violations,
    git_is_isolated,
    isolate_git,
    make_checkout,
    make_remote,
    report_violations,
    run_git,
    smoke_report_violations,
    write_text,
)

LIVE_REMOTES = (
    "https://github.com/OpenTLV/opentlv.git",
    "git://github.com/OpenTLV/opentlv.git",
    "git@github.com:OpenTLV/opentlv.git",
    "ssh://git@github.com/OpenTLV/opentlv.git",
)


def git(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    """Run Git with ``os.environ``, as the code under test does."""
    assert SYSTEM_GIT is not None
    return subprocess.run(
        [str(SYSTEM_GIT), *args],
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=FIXTURE_TIMEOUT_SECONDS,
        check=False,
    )


@unittest.skipIf(SYSTEM_GIT is None, "Git is not installed")
class IsolateGitTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.fixtures = self.base / "fixtures"
        self.fixtures.mkdir()
        self.marker = self.base / "hook-ran"
        self.contributor = self.contributor_setup()

    def contributor_setup(self) -> dict[str, str]:
        """Simulate a contributor whose Git setup would leak into fixtures."""
        hooks = self.base / "hooks"
        hooks.mkdir()
        hook = hooks / "pre-commit"
        write_text(hook, f'#!/bin/sh\necho ran > "{self.marker.as_posix()}"\n')
        hook.chmod(0o755)
        config = self.base / "contributor.gitconfig"
        write_text(
            config,
            "[user]\n"
            "\tname = Contributor\n"
            '[url "https://example.invalid/"]\n'
            "\tinsteadOf = git@github.com:\n"
            "[credential]\n"
            "\thelper = store\n"
            f"[core]\n\thooksPath = {hooks.as_posix()}\n",
        )
        variables = {
            "GIT_CONFIG_GLOBAL": str(config),
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "core.hooksPath",
            "GIT_CONFIG_VALUE_0": hooks.as_posix(),
            "GIT_CONFIG_PARAMETERS": "'commit.gpgsign'='true'",
            "GIT_ASKPASS": "contributor-askpass",
            "SSH_ASKPASS": "contributor-askpass",
            "GIT_SSH_COMMAND": "contributor-ssh",
            "GIT_TEMPLATE_DIR": str(self.base / "templates"),
            "GIT_ALLOW_PROTOCOL": "https:ssh:git:file",
        }
        patcher = mock.patch.dict(os.environ, variables)
        patcher.start()
        self.addCleanup(patcher.stop)
        return variables

    def test_contributor_variables_are_replaced(self) -> None:
        environment = isolate_git(self, self.fixtures)
        for key, value in self.contributor.items():
            with self.subTest(variable=key):
                self.assertNotEqual(os.environ.get(key), value)
        self.assertEqual({key: os.environ[key] for key in environment}, environment)
        self.assertTrue(git_is_isolated())

    def test_contributor_configuration_is_not_read(self) -> None:
        isolate_git(self, self.fixtures)
        checkout = make_checkout(self.base / "checkout")
        listed = run_git("config", "--list", "--show-scope", cwd=checkout)
        self.assertNotIn("Contributor", listed)
        self.assertNotIn("hookspath", listed.lower())
        self.assertNotIn("credential", listed)
        self.assertNotIn("insteadof", listed.lower())
        self.assertFalse(self.marker.exists(), "a contributor hook ran")

    def test_automatic_maintenance_is_disabled(self) -> None:
        # Detached maintenance after a commit could change `.git` after the
        # fixture returns and make snapshot() comparisons fail.
        isolate_git(self, self.fixtures)
        checkout = make_checkout(self.base / "checkout")
        for key, value in (("maintenance.auto", "false"), ("gc.auto", "0")):
            with self.subTest(key=key):
                self.assertEqual(
                    run_git("config", "--get", key, cwd=checkout).strip(), value
                )

    def test_live_remotes_are_refused_without_network(self) -> None:
        isolate_git(self, self.fixtures)
        for url in LIVE_REMOTES:
            with self.subTest(url=url):
                result = git("ls-remote", "--", url, cwd=self.base)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("not allowed", result.stderr)

    def test_fake_ssh_allows_only_local_ssh_remotes(self) -> None:
        remotes = self.base / "remotes"
        isolate_git(self, self.fixtures, remotes=remotes)
        make_remote(remotes, "OpenTLV", "opentlv")
        served = git("ls-remote", "--", LIVE_REMOTES[2], cwd=self.base)
        self.assertEqual(served.returncode, 0, served.stderr)
        self.assertIn("refs/heads/main", served.stdout)
        for url in LIVE_REMOTES[:2]:
            with self.subTest(url=url):
                result = git("ls-remote", "--", url, cwd=self.base)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("not allowed", result.stderr)

    def test_environment_is_restored_after_the_test(self) -> None:
        before = dict(os.environ)
        inner = unittest.TestCase()
        isolate_git(inner, self.fixtures)
        self.assertTrue(git_is_isolated())
        inner.doCleanups()
        self.assertEqual(dict(os.environ), before)
        self.assertFalse(git_is_isolated())

    def test_fixture_commands_refuse_to_run_without_isolation(self) -> None:
        with self.assertRaisesRegex(AssertionError, "isolate_git"):
            run_git("init", "--quiet", cwd=self.base)
        self.assertFalse((self.base / ".git").exists())

    def test_fixtures_keep_the_working_directory_and_clean_up(self) -> None:
        isolate_git(self, self.fixtures)
        cwd = Path.cwd()
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            # Git marks object files read-only, which must not keep the
            # temporary directory from being removed.
            make_remote(directory / "remotes", "OpenTLV", "opentlv")
            make_checkout(directory / "checkout")
        self.assertFalse(directory.exists())
        self.assertEqual(Path.cwd(), cwd)


PINNED = "1" * 40
FOUND = "2" * 40


def passed_report() -> dict[str, Any]:
    """Return a passing report with one repository in the documented format."""
    return {
        "schema": "opentlv-integration-provenance",
        "schema_version": 1,
        "status": "passed",
        "scenario": "sibling",
        "workspace": {
            "revision": "3" * 40,
            "status": "verified",
            "checks": {
                "checkout": "passed",
                "revision": "passed",
                "hidden-changes": "passed",
                "clean-work-tree": "passed",
            },
            "problem": None,
        },
        "repositories": [
            {
                "directory": "opentlv",
                "expected": {
                    "repository": "github.com/OpenTLV/opentlv",
                    "revision": PINNED,
                },
                "actual": {
                    "repository": "github.com/OpenTLV/opentlv",
                    "revision": PINNED,
                },
                "status": "verified",
                "checks": {
                    "checkout": "passed",
                    "origin": "passed",
                    "revision": "passed",
                    "hidden-changes": "passed",
                    "clean-work-tree": "passed",
                },
                "problem": None,
            }
        ],
        "problems": [],
    }


def failed_report() -> dict[str, Any]:
    """Return the passing report with its repository at another commit."""
    report = passed_report()
    entry = report["repositories"][0]
    message = f"is at {FOUND}, not at the pinned commit {PINNED}"
    entry["actual"]["revision"] = FOUND
    entry["status"] = "failed"
    entry["checks"].update(
        {
            "revision": "failed",
            "hidden-changes": "not-run",
            "clean-work-tree": "not-run",
        }
    )
    entry["problem"] = message
    report["status"] = "failed"
    report["problems"] = [
        {
            "source": "github.com/OpenTLV/opentlv",
            "location": "<checkouts>/opentlv",
            "message": message,
        }
    ]
    return report


class ReportViolationsTest(unittest.TestCase):
    """The report check must reject every report that breaks the format."""

    def assertRejected(self, report: dict[str, Any], expected: str) -> None:
        violations = report_violations(report)
        self.assertTrue(
            any(expected in item for item in violations),
            f"{expected!r} not in {violations}",
        )

    def test_documented_reports_are_accepted(self) -> None:
        self.assertEqual(report_violations(passed_report()), [])
        self.assertEqual(report_violations(failed_report()), [])

    def test_keys_and_their_order(self) -> None:
        report = passed_report()
        del report["problems"]
        self.assertRejected(report, "report: has keys")
        report = passed_report()
        report["workspace"] = dict(reversed(list(report["workspace"].items())))
        self.assertRejected(report, "workspace: has keys")
        report = passed_report()
        report["repositories"][0]["extra"] = True
        self.assertRejected(report, "repositories[0]: has keys")
        self.assertRejected([], "report: is not an object")

    def test_values(self) -> None:
        cases = {
            "schema": ("schema", "other"),
            "schema_version": ("schema_version", True),
            "status: 'ok'": ("status", "ok"),
            "scenario": ("scenario", "local"),
        }
        for expected, (key, value) in cases.items():
            with self.subTest(key=key):
                report = passed_report()
                report[key] = value
                self.assertRejected(report, expected)
        report = passed_report()
        report["workspace"]["revision"] = "HEAD"
        self.assertRejected(report, "workspace.revision: 'HEAD' is not a full SHA")
        report = passed_report()
        report["repositories"][0]["expected"]["revision"] = PINNED[:7]
        self.assertRejected(report, "expected.revision: is not a full SHA")
        report = passed_report()
        report["repositories"][0]["checks"]["origin"] = "skipped"
        self.assertRejected(report, "has an outcome that is not documented")

    def test_checks_stop_at_the_first_failure(self) -> None:
        report = failed_report()
        report["repositories"][0]["checks"]["clean-work-tree"] = "passed"
        self.assertRejected(report, "a check ran after a failed check")

    def test_status_must_agree_with_checks_and_problems(self) -> None:
        report = failed_report()
        report["status"] = "passed"
        self.assertRejected(report, "status: is passed")
        report = passed_report()
        report["status"] = "failed"
        self.assertRejected(report, "status: is failed, but every check passed")
        report = failed_report()
        report["repositories"][0]["status"] = "verified"
        self.assertRejected(report, "is verified, but a check did not pass")
        report = passed_report()
        report["repositories"][0]["actual"]["revision"] = FOUND
        self.assertRejected(report, "actual differs from expected")
        report = passed_report()
        report["repositories"] = []
        self.assertRejected(report, "status: is passed")

    def test_problems_must_be_listed(self) -> None:
        report = failed_report()
        report["problems"] = []
        self.assertRejected(report, "problem: is not listed under problems")
        self.assertRejected(report, "problems: is empty, but the run failed")
        report = failed_report()
        report["repositories"][0]["problem"] = None
        self.assertRejected(report, "failed without a problem")

    def test_not_checked_evidence_records_nothing(self) -> None:
        report = failed_report()
        entry = report["repositories"][0]
        entry["status"] = "not-checked"
        self.assertRejected(report, "is not checked, but a check ran")
        self.assertRejected(report, "actual: is recorded, but nothing was checked")

    def test_reports_are_not_changed(self) -> None:
        report = failed_report()
        before = copy.deepcopy(report)
        report_violations(report)
        self.assertEqual(report, before)


if __name__ == "__main__":
    unittest.main()


SMOKE_STEP_NAMES = (
    "configure",
    "build",
    "install",
    "examples-configure",
    "examples-build",
    "examples-test",
    "examples-output",
)


def passed_smoke_report() -> dict[str, Any]:
    """Return a passing Core smoke report in the documented format."""
    provenance = passed_report()
    return {
        "schema": "opentlv-core-smoke",
        "schema_version": 1,
        "status": "passed",
        "scenario": "remote",
        "workspace": provenance["workspace"],
        "repository": provenance["repositories"][0],
        "toolchain": {
            "system": "Linux",
            "machine": "x86_64",
            "cmake": "3.31.6",
            "c_compiler": "GNU 13.3.0",
            "cxx_compiler": "GNU 13.3.0",
        },
        "steps": [
            {
                "name": name,
                "outcome": "passed",
                "exit_status": 0,
                "command": ["cmake", "--build", "<smoke>/build"],
                "log": f"logs/{name}.log",
                "problem": None,
            }
            for name in SMOKE_STEP_NAMES
        ],
        "source_unchanged": True,
        "problems": [],
    }


def not_run(name: str) -> dict[str, Any]:
    return {
        "name": name,
        "outcome": "not-run",
        "exit_status": None,
        "command": None,
        "log": None,
        "problem": None,
    }


def failed_smoke_report() -> dict[str, Any]:
    """Return the passing smoke report with a failed build step."""
    report = passed_smoke_report()
    message = "cmake failed with exit status 2; see logs/build.log"
    report["steps"][1].update(outcome="failed", exit_status=2, problem=message)
    report["steps"][2:] = [not_run(name) for name in SMOKE_STEP_NAMES[2:]]
    report["status"] = "failed"
    report["problems"] = [
        {"source": "core smoke", "location": "build", "message": message}
    ]
    return report


def unavailable_smoke_report() -> dict[str, Any]:
    """Return a smoke report without CMake."""
    report = passed_smoke_report()
    report["status"] = "unavailable"
    report["toolchain"].update(cmake=None, c_compiler=None, cxx_compiler=None)
    report["steps"] = [not_run(name) for name in SMOKE_STEP_NAMES]
    report["source_unchanged"] = None
    report["problems"] = [
        {"source": "cmake", "location": None, "message": "cmake not found"}
    ]
    return report


class SmokeReportViolationsTest(unittest.TestCase):
    """The smoke report check must reject every report that breaks the format."""

    def assertRejected(self, report: dict[str, Any], expected: str) -> None:
        violations = smoke_report_violations(report)
        self.assertTrue(
            any(expected in item for item in violations),
            f"{expected!r} not in {violations}",
        )

    def test_documented_reports_are_accepted(self) -> None:
        for report in (
            passed_smoke_report(),
            failed_smoke_report(),
            unavailable_smoke_report(),
        ):
            with self.subTest(status=report["status"]):
                self.assertEqual(smoke_report_violations(report), [])
        report = failed_smoke_report()
        report["repository"] = None
        self.assertEqual(smoke_report_violations(report), [])

    def test_keys_and_values(self) -> None:
        report = passed_smoke_report()
        del report["toolchain"]
        self.assertRejected(report, "report: has keys")
        report = passed_smoke_report()
        report["schema"] = "opentlv-integration-provenance"
        self.assertRejected(report, "schema:")
        report = passed_smoke_report()
        report["status"] = "skipped"
        self.assertRejected(report, "status: 'skipped'")
        report = passed_smoke_report()
        report["toolchain"]["cmake"] = ""
        self.assertRejected(report, "toolchain.cmake")

    def test_steps_are_documented_and_stop_at_a_failure(self) -> None:
        report = passed_smoke_report()
        report["steps"].reverse()
        self.assertRejected(report, "steps[0].name")
        report = passed_smoke_report()
        del report["steps"][-1]
        self.assertRejected(report, "steps: is not a list")
        report = failed_smoke_report()
        report["steps"][2].update(outcome="passed", exit_status=0, problem=None)
        report["steps"][2].update(command=["cmake"], log="logs/install.log")
        self.assertRejected(report, "a step after a failure")
        report = failed_smoke_report()
        report["steps"][3]["log"] = "logs/examples-configure.log"
        self.assertRejected(report, "did not run, but records a run")
        report = passed_smoke_report()
        report["steps"][0]["log"] = "configure.log"
        self.assertRejected(report, "is not the log of the step")

    def test_status_must_agree_with_the_evidence(self) -> None:
        report = failed_smoke_report()
        report["status"] = "passed"
        self.assertRejected(report, "status: passed does not match")
        report = passed_smoke_report()
        report["source_unchanged"] = False
        self.assertRejected(report, "status: passed does not match")
        report = passed_smoke_report()
        report["source_unchanged"] = None
        self.assertRejected(report, "source_unchanged")
        report = unavailable_smoke_report()
        report["repository"] = failed_report()["repositories"][0]
        report["problems"].append(failed_report()["problems"][0])
        self.assertRejected(report, "status: is unavailable")
        report = unavailable_smoke_report()
        report["problems"] = []
        self.assertRejected(report, "problems: is empty")

    def test_failures_must_be_listed(self) -> None:
        report = failed_smoke_report()
        report["problems"][0]["source"] = "cmake"
        self.assertRejected(report, "steps[1].problem: is not listed")
        report = failed_smoke_report()
        report["repository"] = failed_report()["repositories"][0]
        self.assertRejected(report, "repository.problem: is not listed")

    def test_reports_are_not_changed(self) -> None:
        report = failed_smoke_report()
        original = copy.deepcopy(report)
        smoke_report_violations(report)
        self.assertEqual(report, original)


PIN = "1" * 40
WORKSPACE = "a" * 40


def passed_full_report() -> dict[str, Any]:
    """Return a passing aggregated report with the Core smoke."""
    return {
        "schema": "opentlv-full-integration",
        "schema_version": 1,
        "status": "passed",
        "workspace": {"revision": WORKSPACE},
        "options": {"transport": "https", "core_smoke": "remote"},
        "platform": {"system": "Linux", "machine": "x86_64", "python": "3.13.1"},
        "runs": [
            {
                "name": name,
                "scope": "checkout-provenance",
                "scenario": name,
                "outcome": "passed",
                "exit_status": 0,
                "report": f"{name}.json",
            }
            for name in ("sibling", "remote")
        ]
        + [
            {
                "name": "core-smoke",
                "scope": "core-runtime",
                "scenario": "remote",
                "outcome": "passed",
                "exit_status": 0,
                "report": "core-smoke/report.json",
            }
        ],
        "repositories": [
            {
                "directory": "opentlv",
                "repository": "github.com/OpenTLV/opentlv",
                "revision": PIN,
                "actual": {"sibling": PIN, "remote": PIN, "core-smoke": PIN},
                "verified_in": ["sibling", "remote"],
                "contract": "core-smoke",
                "coverage": "runtime",
            }
        ],
        "durations_ms": {"sibling": 10, "remote": 20, "core-smoke": 30, "total": 61},
        "problems": [],
    }


def unavailable_full_report() -> dict[str, Any]:
    """Return the passing aggregated report with an unavailable smoke."""
    report = passed_full_report()
    report["status"] = "failed"
    report["runs"][2].update(outcome="unavailable", exit_status=3)
    report["repositories"][0]["coverage"] = "checkout-only"
    report["problems"] = [
        {
            "run": "core-smoke",
            "source": "cmake",
            "location": None,
            "message": "cmake not found",
        }
    ]
    return report


def unrequested_full_report() -> dict[str, Any]:
    """Return the passing aggregated report without the Core smoke."""
    report = passed_full_report()
    report["options"]["core_smoke"] = None
    report["runs"][2].update(
        scenario=None, outcome="not-requested", exit_status=None, report=None
    )
    report["repositories"][0]["actual"]["core-smoke"] = None
    report["repositories"][0]["coverage"] = "checkout-only"
    report["durations_ms"]["core-smoke"] = None
    return report


class FullReportViolationsTest(unittest.TestCase):
    """The aggregated report check must reject every report that breaks the format."""

    def assertRejected(self, report: dict[str, Any], expected: str) -> None:
        violations = full_report_violations(report)
        self.assertTrue(
            any(expected in item for item in violations),
            f"{expected!r} not in {violations}",
        )

    def test_documented_reports_are_accepted(self) -> None:
        for report in (
            passed_full_report(),
            unavailable_full_report(),
            unrequested_full_report(),
        ):
            with self.subTest(report=report["runs"][2]["outcome"]):
                self.assertEqual(full_report_violations(report), [])

    def test_keys_and_values(self) -> None:
        report = passed_full_report()
        del report["durations_ms"]
        self.assertRejected(report, "report: has keys")
        report = passed_full_report()
        report["schema"] = "opentlv-core-smoke"
        self.assertRejected(report, "schema:")
        report = passed_full_report()
        report["options"]["core_smoke"] = "both"
        self.assertRejected(report, "options.core_smoke")
        report = passed_full_report()
        report["durations_ms"]["total"] = 1.5
        self.assertRejected(report, "durations_ms.total")
        report = passed_full_report()
        report["durations_ms"]["total"] = None
        self.assertRejected(report, "durations_ms.total: is null")
        report = passed_full_report()
        report["problems"] = [
            {"run": "other", "source": "x", "location": None, "message": "y"}
        ]
        self.assertRejected(report, "problems[0].run")

    def test_runs_follow_the_documented_order_and_outcomes(self) -> None:
        report = passed_full_report()
        report["runs"].reverse()
        self.assertRejected(report, "runs[0].name")
        report = passed_full_report()
        report["runs"][0]["outcome"] = "unavailable"
        self.assertRejected(report, "runs[0].outcome")
        report = passed_full_report()
        report["runs"][1]["exit_status"] = 1
        self.assertRejected(report, "runs[1]: is passed, but its exit status")
        report = passed_full_report()
        report["runs"][2]["report"] = "/tmp/report.json"
        self.assertRejected(report, "runs[2].report")
        report = unavailable_full_report()
        report["runs"][2]["exit_status"] = 0
        self.assertRejected(report, "runs[2]: is unavailable")
        report = unrequested_full_report()
        report["runs"][2]["outcome"] = "passed"
        self.assertRejected(report, "runs[2]: not-requested does not match")
        report = passed_full_report()
        report["runs"][2]["scenario"] = "sibling"
        self.assertRejected(report, "runs[2].scenario")

    def test_coverage_must_follow_the_evidence(self) -> None:
        report = unavailable_full_report()
        report["repositories"][0]["coverage"] = "runtime"
        self.assertRejected(report, "coverage: 'runtime' is not 'checkout-only'")
        report = passed_full_report()
        report["repositories"][0]["verified_in"] = ["remote"]
        self.assertRejected(report, "coverage: 'runtime' is not 'incomplete'")
        report = passed_full_report()
        report["repositories"][0]["actual"]["core-smoke"] = None
        self.assertRejected(report, "actual.core-smoke")
        report = passed_full_report()
        report["repositories"][0]["actual"]["sibling"] = WORKSPACE
        self.assertRejected(report, "differs from the pin in a verifying scenario")
        report = passed_full_report()
        report["repositories"][0]["verified_in"] = ["remote", "sibling"]
        self.assertRejected(report, "verified_in")

    def test_status_must_agree_with_the_evidence_and_problems(self) -> None:
        report = unavailable_full_report()
        report["status"] = "passed"
        self.assertRejected(report, "status: is passed, but")
        report = unavailable_full_report()
        report["problems"] = []
        self.assertRejected(report, "problems: is empty, but the run failed")
        report = passed_full_report()
        report["repositories"] = []
        self.assertRejected(report, "status: is passed, but")
        report = passed_full_report()
        report["repositories"][0]["contract"] = None
        self.assertRejected(report, "status: is passed, but")
        report = passed_full_report()
        report["workspace"]["revision"] = None
        self.assertRejected(report, "status: is passed, but")

    def test_reports_are_not_changed(self) -> None:
        report = unavailable_full_report()
        original = copy.deepcopy(report)
        full_report_violations(report)
        self.assertEqual(report, original)
