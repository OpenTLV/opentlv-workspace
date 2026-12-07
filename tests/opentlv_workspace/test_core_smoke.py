# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from opentlv_workspace import core_smoke
from opentlv_workspace.core_smoke import (
    EXPECTED_OUTPUT,
    Layout,
    SmokeStatus,
    Step,
    Toolchain,
    ToolchainError,
    build_smoke_report,
    collect_smoke,
    discover_toolchain,
    find_cmake,
    package_problem,
    run_steps,
    smoke_commands,
)
from opentlv_workspace.inventory import Repository
from opentlv_workspace.provenance import render_report
from opentlv_workspace.remotes import Transport
from opentlv_workspace.selection import Component, Scenario
from opentlv_workspace.verification import Outcome
from tests.support import (
    SYSTEM_GIT,
    VALID_ENTRIES,
    VALID_PINS,
    commit_all,
    fake_toolchain_commands,
    inventory_text,
    isolate_git,
    make_executable,
    make_fake_cmake,
    make_pinned_workspace,
    manifest_text,
    run_git,
    smoke_report_violations,
    snapshot,
    workspace_text,
    write_text,
)

CMAKE_NAME = "cmake.exe" if sys.platform == "win32" else "cmake"


class TemporaryTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        for key in [key for key in os.environ if key.upper().startswith("FAKE_SMOKE_")]:
            del os.environ[key]


class FindCMakeTest(TemporaryTest):
    def test_searches_the_absolute_path_directories(self) -> None:
        directory = self.tmp / "bin"
        directory.mkdir()
        expected = make_executable(directory / CMAKE_NAME)
        search_path = os.pathsep.join(["relative", str(self.tmp), str(directory)])
        self.assertEqual(find_cmake(search_path=search_path), expected)

    def test_missing_cmake_names_the_install_hint(self) -> None:
        with self.assertRaisesRegex(ToolchainError, "not found in the absolute PATH"):
            find_cmake(search_path=str(self.tmp))

    def test_explicit_path_must_be_a_file(self) -> None:
        with self.assertRaisesRegex(ToolchainError, "is not a file"):
            find_cmake(self.tmp / "missing" / CMAKE_NAME)
        with self.assertRaisesRegex(ToolchainError, "is not a file"):
            find_cmake(self.tmp)


class DiscoverToolchainTest(TemporaryTest):
    def setUp(self) -> None:
        super().setUp()
        self.cmake = make_fake_cmake(self.tmp / "tools")

    def test_finds_ctest_next_to_cmake_and_reads_the_version(self) -> None:
        toolchain = discover_toolchain(self.cmake)
        self.assertEqual(toolchain.cmake, (str(self.cmake),))
        self.assertEqual(
            toolchain.ctest, (str(self.cmake.with_name("ctest" + self.cmake.suffix)),)
        )
        self.assertEqual(toolchain.version, "3.31.6")

    def test_keeps_a_version_suffix(self) -> None:
        os.environ["FAKE_SMOKE_VERSION"] = "cmake version 4.3.1-msvc1"
        self.assertEqual(discover_toolchain(self.cmake).version, "4.3.1-msvc1")

    def test_rejects_cmake_older_than_3_15(self) -> None:
        os.environ["FAKE_SMOKE_VERSION"] = "cmake version 3.14.7"
        with self.assertRaisesRegex(
            ToolchainError, r"CMake 3\.14\.7 is older than 3\.15"
        ):
            discover_toolchain(self.cmake)

    def test_rejects_output_without_a_version(self) -> None:
        os.environ["FAKE_SMOKE_VERSION"] = "not cmake"
        with self.assertRaisesRegex(ToolchainError, "printed no version"):
            discover_toolchain(self.cmake)

    def test_requires_ctest_from_the_same_installation(self) -> None:
        self.cmake.with_name("ctest" + self.cmake.suffix).unlink()
        with self.assertRaisesRegex(ToolchainError, "CTest must come from the same"):
            discover_toolchain(self.cmake)

    def test_cmake_that_cannot_run_is_reported(self) -> None:
        with self.assertRaisesRegex(ToolchainError, "cannot run"):
            core_smoke.cmake_version((str(self.tmp / "missing"),))


class SmokeCommandsTest(unittest.TestCase):
    def test_commands_follow_the_core_readme(self) -> None:
        source, work = Path("/src/opentlv"), Path("/tmp/smoke")
        layout = Layout(source, work)
        commands = smoke_commands(layout)
        self.assertEqual([command.step for command in commands], list(Step))
        shown = [(command.program, *command.args) for command in commands]
        build, install = str(work / "build"), str(work / "install")
        examples = str(work / "build-examples")
        self.assertEqual(
            shown,
            [
                ("cmake", "-S", str(source), "-B", build, "-DCMAKE_BUILD_TYPE=Release"),
                ("cmake", "--build", build, "--config", "Release"),
                (
                    "cmake",
                    "--install",
                    build,
                    "--config",
                    "Release",
                    "--prefix",
                    install,
                ),
                (
                    "cmake",
                    "-S",
                    str(source / "examples"),
                    "-B",
                    examples,
                    "-DCMAKE_BUILD_TYPE=Release",
                    f"-DCMAKE_PREFIX_PATH={install}",
                ),
                ("cmake", "--build", examples, "--config", "Release"),
                ("ctest", "-C", "Release", "-V"),
                ("ctest", "-C", "Release", "--show-only=json-v1"),
            ],
        )
        self.assertEqual(commands[-1].directory, work / "build-examples")
        self.assertTrue(all(command.directory == work for command in commands[:5]))

    def test_environment_hides_other_packages_and_build_servers(self) -> None:
        variables = {"OpenTLV_DIR": "/x", "OPENTLV_ROOT": "/y", "DESTDIR": "/z"}
        with mock.patch.dict(os.environ, variables):
            environment = core_smoke.smoke_environment()
        self.assertFalse(
            {key.upper() for key in environment}
            & {"OPENTLV_DIR", "OPENTLV_ROOT", "DESTDIR"}
        )
        self.assertEqual(environment["MSBUILDDISABLENODEREUSE"], "1")


class RunStepsTest(TemporaryTest):
    def setUp(self) -> None:
        super().setUp()
        cmake, ctest = fake_toolchain_commands(self.tmp / "tools")
        self.toolchain = Toolchain(cmake, ctest, "3.31.6")
        self.source = self.tmp / "source"
        self.source.mkdir()
        self.work = self.tmp / "work"
        self.work.mkdir()
        self.logs = self.tmp / "logs"
        self.logs.mkdir()
        self.layout = Layout(self.source, self.work)

    def run_steps(self) -> tuple[tuple[core_smoke.StepResult, ...], dict[str, str]]:
        return run_steps(
            self.toolchain,
            self.layout,
            self.logs,
            lambda text: text.replace(str(self.tmp), "<test>").replace(
                self.tmp.as_posix(), "<test>"
            ),
        )

    def outcomes(self, results: tuple[core_smoke.StepResult, ...]) -> list[str]:
        return [result.outcome.value for result in results]

    def test_every_step_passes_and_keeps_a_redacted_log(self) -> None:
        record = self.tmp / "record.jsonl"
        os.environ["FAKE_SMOKE_RECORD"] = str(record)
        os.environ["OpenTLV_DIR"] = str(self.tmp / "elsewhere")
        results, compilers = self.run_steps()
        self.assertEqual(self.outcomes(results), ["passed"] * len(Step))
        self.assertEqual(compilers, {"C": "Fake 1.0", "CXX": "Fake++ 2.0"})
        for step in Step:
            log = (self.logs / f"{step.value}.log").read_text(encoding="utf-8")
            self.assertNotIn(str(self.tmp), log)
            self.assertNotIn(self.tmp.as_posix(), log)
        log = (self.logs / "configure.log").read_text(encoding="utf-8")
        self.assertTrue(log.startswith("$ cmake -S <test>"))
        output = (self.logs / "examples-output.log").read_text(encoding="utf-8")
        self.assertIn(
            "$ opentlv-read\ntag 12 34, value AA BB CC\nexit status 0", output
        )
        calls = [json.loads(line) for line in record.read_text("utf-8").splitlines()]
        self.assertEqual([call[0] for call in calls], [step.value for step in Step])
        # No other OpenTLV package or build server is visible to a step.
        self.assertTrue(all(call[4] == ["MSBUILDDISABLENODEREUSE"] for call in calls))

    def test_failed_step_stops_the_steps_after_it(self) -> None:
        os.environ["FAKE_SMOKE_FAIL"] = "build"
        results, _ = self.run_steps()
        self.assertEqual(
            self.outcomes(results),
            ["passed", "failed", *["not-run"] * (len(Step) - 2)],
        )
        failed = results[1]
        self.assertEqual(failed.returncode, 2)
        self.assertEqual(
            failed.problem,
            "cmake failed with exit status 2; see logs/build.log",
        )
        self.assertIn(
            "fake build failure", (self.logs / "build.log").read_text("utf-8")
        )
        self.assertFalse((self.logs / "install.log").exists())
        self.assertIsNone(results[2].returncode)

    def test_step_that_exceeds_its_time_limit_fails(self) -> None:
        os.environ["FAKE_SMOKE_SLEEP"] = "configure"
        with mock.patch.dict(core_smoke.TIMEOUTS, {Step.CONFIGURE: 1}):
            results, _ = self.run_steps()
        self.assertEqual(results[0].outcome, Outcome.FAILED)
        self.assertIsNone(results[0].returncode)
        self.assertEqual(
            results[0].problem,
            "cmake did not finish within 1 seconds; see logs/configure.log",
        )
        self.assertIn(
            "did not finish within 1 seconds",
            (self.logs / "configure.log").read_text("utf-8"),
        )

    def test_program_that_cannot_start_fails(self) -> None:
        missing = str(self.tmp / "missing" / CMAKE_NAME)
        self.toolchain = Toolchain((missing,), (missing,), "3.31.6")
        results, _ = self.run_steps()
        self.assertEqual(results[0].outcome, Outcome.FAILED)
        self.assertRegex(results[0].problem or "", r"^cmake cannot be run: ")

    def test_examples_must_use_the_installed_package(self) -> None:
        os.environ["FAKE_SMOKE_PACKAGE"] = (self.tmp / "system" / "OpenTLV").as_posix()
        results, _ = self.run_steps()
        self.assertEqual(results[3].outcome, Outcome.FAILED)
        self.assertRegex(
            results[3].problem or "",
            r"^the examples found the OpenTLV package in .*, not in the package "
            r"that the smoke installed in ",
        )

    def test_wrong_example_output_fails(self) -> None:
        os.environ["FAKE_SMOKE_TESTS"] = json.dumps(
            {**EXPECTED_OUTPUT, "opentlv-read": "tag 12 34, value AA BB"}
        )
        results, _ = self.run_steps()
        self.assertEqual(results[-1].outcome, Outcome.FAILED)
        self.assertEqual(
            results[-1].problem,
            "test opentlv-read printed 'tag 12 34, value AA BB', not the documented "
            "'tag 12 34, value AA BB CC'; see logs/examples-output.log",
        )

    def test_failing_example_program_fails(self) -> None:
        os.environ["FAKE_SMOKE_TESTS"] = json.dumps(
            {**EXPECTED_OUTPUT, "opentlv-write": "<fail>"}
        )
        results, _ = self.run_steps()
        self.assertEqual(
            results[-1].problem,
            "test opentlv-write failed with exit status 4; see "
            "logs/examples-output.log",
        )

    def test_missing_or_extra_example_tests_fail(self) -> None:
        missing = dict(EXPECTED_OUTPUT)
        del missing["opentlv-write-cpp"]
        extra = {**EXPECTED_OUTPUT, "other": "x"}
        for tests in (missing, extra, {}):
            with self.subTest(tests=sorted(tests)):
                os.environ["FAKE_SMOKE_TESTS"] = json.dumps(tests)
                results, _ = self.run_steps()
                self.assertRegex(
                    results[-1].problem or "",
                    r"^the examples define the tests .*, not the documented ",
                )

    def test_unreadable_test_list_fails(self) -> None:
        for output in ("", "not json", '{"tests": [{"name": "x"}]}'):
            with self.subTest(output=output):
                tests, problem = core_smoke._listed_tests(output)
                self.assertEqual(tests, {})
                self.assertIsNotNone(problem)


class PackageProblemTest(TemporaryTest):
    def test_missing_cache_or_entry_is_a_problem(self) -> None:
        layout = Layout(self.tmp / "source", self.tmp / "work")
        self.assertRegex(package_problem(layout) or "", "cannot be read")
        layout.examples.mkdir(parents=True)
        write_text(layout.examples / "CMakeCache.txt", "OTHER:PATH=x\n")
        self.assertEqual(
            package_problem(layout),
            "the examples did not record which OpenTLV package they found",
        )

    def test_package_inside_the_prefix_is_accepted(self) -> None:
        layout = Layout(self.tmp / "source", self.tmp / "work")
        layout.examples.mkdir(parents=True)
        package = (layout.install / "lib" / "cmake" / "OpenTLV").as_posix()
        write_text(layout.examples / "CMakeCache.txt", f"OpenTLV_DIR:PATH={package}\n")
        self.assertIsNone(package_problem(layout))

    def test_prefix_with_a_longer_name_is_not_inside(self) -> None:
        layout = Layout(self.tmp / "source", self.tmp / "work")
        layout.examples.mkdir(parents=True)
        package = (self.tmp / "work" / "install-other" / "lib").as_posix()
        write_text(layout.examples / "CMakeCache.txt", f"OpenTLV_DIR:PATH={package}\n")
        self.assertIsNotNone(package_problem(layout))


@unittest.skipIf(SYSTEM_GIT is None, "Git is not installed")
class CollectSmokeTest(TemporaryTest):
    def setUp(self) -> None:
        super().setUp()
        isolate_git(self, self.tmp, remotes=self.tmp / "remotes")
        self.workspace = make_pinned_workspace(self.tmp)
        self.host = self.workspace.host
        cmake, ctest = fake_toolchain_commands(self.tmp / "tools")
        self.toolchain = Toolchain(cmake, ctest, "3.31.6")
        self.output = self.tmp / "output"
        self.temporary = self.tmp / "temporary"
        self.temporary.mkdir()

    def collect(
        self, scenario: Scenario, **options: Any
    ) -> tuple[core_smoke.SmokeEvidence, dict[str, Any]]:
        options.setdefault("toolchain", self.toolchain)
        evidence = collect_smoke(
            self.host,
            scenario,
            Transport.SSH,
            output=self.output,
            base=self.temporary,
            **options,
        )
        report = build_smoke_report(evidence)
        self.assertEqual(smoke_report_violations(report), [])
        text = render_report(report)
        self.assertNotIn(str(self.tmp), text)
        self.assertNotIn(self.tmp.as_posix(), text)
        # Every temporary directory is removed, also after a failure.
        self.assertEqual(os.listdir(self.temporary), [])
        return evidence, report

    def test_sibling_smoke_passes_without_changing_the_checkouts(self) -> None:
        self.workspace.make_siblings()
        before = snapshot(self.workspace.parent)
        evidence, report = self.collect(Scenario.SIBLING)
        self.assertEqual(evidence.status, SmokeStatus.PASSED, evidence.diagnostics)
        self.assertEqual(snapshot(self.workspace.parent), before)
        self.assertEqual(report["status"], "passed")
        self.assertEqual(
            report["repository"]["expected"],
            {
                "repository": "github.com/OpenTLV/opentlv",
                "revision": self.workspace.revisions["opentlv"],
            },
        )
        self.assertEqual(
            report["repository"]["actual"], report["repository"]["expected"]
        )
        self.assertTrue(report["source_unchanged"])
        self.assertEqual(report["toolchain"]["cmake"], "3.31.6")
        self.assertEqual(report["toolchain"]["cxx_compiler"], "Fake++ 2.0")
        self.assertEqual(
            report["steps"][0]["command"],
            [
                "cmake",
                "-S",
                os.path.join("<checkouts>", "opentlv"),
                "-B",
                os.path.join("<smoke>", "build"),
                "-DCMAKE_BUILD_TYPE=Release",
            ],
        )
        self.assertEqual(
            sorted(path.name for path in (self.output / "logs").iterdir()),
            sorted(f"{step.value}.log" for step in Step),
        )

    def test_remote_smoke_checks_out_only_core(self) -> None:
        record = self.tmp / "record.jsonl"
        os.environ["FAKE_SMOKE_RECORD"] = str(record)
        evidence, report = self.collect(Scenario.REMOTE)
        self.assertEqual(evidence.status, SmokeStatus.PASSED, evidence.diagnostics)
        self.assertEqual(report["scenario"], "remote")
        self.assertEqual(report["repository"]["directory"], "opentlv")
        configure = json.loads(record.read_text("utf-8").splitlines()[0])
        self.assertEqual(Path(configure[2][1]).name, "opentlv")

    def test_repeated_runs_write_the_same_report(self) -> None:
        self.workspace.make_siblings()
        first = render_report(self.collect(Scenario.SIBLING)[1])
        second = render_report(self.collect(Scenario.SIBLING)[1])
        self.assertEqual(first, second)

    def test_missing_cmake_makes_the_smoke_unavailable(self) -> None:
        self.workspace.make_siblings()
        evidence, report = self.collect(
            Scenario.SIBLING, toolchain=None, cmake=self.tmp / "missing" / "cmake"
        )
        self.assertEqual(evidence.status, SmokeStatus.UNAVAILABLE)
        self.assertEqual(report["status"], "unavailable")
        self.assertEqual(report["repository"]["status"], "verified")
        self.assertTrue(all(step["outcome"] == "not-run" for step in report["steps"]))
        self.assertIsNone(report["source_unchanged"])
        self.assertEqual([item["source"] for item in report["problems"]], ["cmake"])
        self.assertFalse((self.output / "logs").exists())

    def test_old_cmake_makes_the_smoke_unavailable(self) -> None:
        self.workspace.make_siblings()
        os.environ["FAKE_SMOKE_VERSION"] = "cmake version 3.10.2"
        cmake = make_fake_cmake(self.tmp / "old")
        evidence, report = self.collect(Scenario.SIBLING, toolchain=None, cmake=cmake)
        self.assertEqual(evidence.status, SmokeStatus.UNAVAILABLE)
        self.assertIn("older than 3.15", report["problems"][0]["message"])

    def test_unavailable_smoke_with_a_failed_check_fails(self) -> None:
        # The sibling Core checkout is missing, so the smoke fails although
        # it could not have run anyway.
        evidence, report = self.collect(
            Scenario.SIBLING, toolchain=None, cmake=self.tmp / "missing" / "cmake"
        )
        self.assertEqual(evidence.status, SmokeStatus.FAILED)
        self.assertEqual(report["repository"]["status"], "failed")
        self.assertEqual(
            [item["source"] for item in report["problems"]],
            ["cmake", "github.com/OpenTLV/opentlv"],
        )

    def test_sibling_at_another_commit_is_never_built(self) -> None:
        paths = self.workspace.make_siblings()
        write_text(paths["opentlv"] / "extra.txt", "x\n")
        commit_all(paths["opentlv"], "Move away from the pin")
        record = self.tmp / "record.jsonl"
        os.environ["FAKE_SMOKE_RECORD"] = str(record)
        evidence, report = self.collect(Scenario.SIBLING)
        self.assertEqual(evidence.status, SmokeStatus.FAILED)
        self.assertEqual(report["repository"]["checks"]["revision"], "failed")
        self.assertFalse(record.exists())
        self.assertTrue(all(step["outcome"] == "not-run" for step in report["steps"]))

    def test_step_that_changes_the_source_fails_the_smoke(self) -> None:
        paths = self.workspace.make_siblings()
        os.environ["FAKE_SMOKE_TOUCH"] = "generated.txt"
        evidence, report = self.collect(Scenario.SIBLING)
        self.assertEqual(evidence.status, SmokeStatus.FAILED)
        self.assertFalse(report["source_unchanged"])
        self.assertTrue(all(step["outcome"] == "passed" for step in report["steps"]))
        self.assertRegex(
            report["problems"][-1]["message"],
            "^failed verification after the smoke, so a step changed the checkout: ",
        )
        self.assertTrue((paths["opentlv"] / "generated.txt").exists())

    def test_failed_step_fails_the_smoke(self) -> None:
        self.workspace.make_siblings()
        os.environ["FAKE_SMOKE_FAIL"] = "examples-build"
        evidence, report = self.collect(Scenario.SIBLING)
        self.assertEqual(evidence.status, SmokeStatus.FAILED)
        self.assertEqual(
            [step["outcome"] for step in report["steps"]],
            ["passed"] * 4 + ["failed", "not-run", "not-run"],
        )
        self.assertEqual(
            report["problems"],
            [
                {
                    "source": "core smoke",
                    "location": "examples-build",
                    "message": (
                        "cmake failed with exit status 2; see logs/examples-build.log"
                    ),
                }
            ],
        )
        self.assertTrue(report["source_unchanged"])

    def test_dirty_workspace_fails_but_the_smoke_still_runs(self) -> None:
        self.workspace.make_siblings()
        write_text(self.host / "untracked.txt", "x\n")
        evidence, report = self.collect(Scenario.SIBLING)
        self.assertEqual(evidence.status, SmokeStatus.FAILED)
        self.assertEqual(report["workspace"]["status"], "failed")
        self.assertTrue(all(step["outcome"] == "passed" for step in report["steps"]))

    def test_logs_of_an_earlier_run_are_removed(self) -> None:
        self.workspace.make_siblings()
        stale = self.output / "logs" / "examples-output.log"
        stale.parent.mkdir(parents=True)
        write_text(stale, "stale\n")
        os.environ["FAKE_SMOKE_FAIL"] = "configure"
        self.collect(Scenario.SIBLING)
        self.assertFalse(stale.exists())

    def test_manifest_without_core_fails(self) -> None:
        entries = [item for item in VALID_ENTRIES if item["name"] != "opentlv"]
        pins = [item for item in VALID_PINS if item["name"] != "opentlv"]
        write_text(self.host / "repositories.toml", inventory_text(entries))
        write_text(self.host / "opentlv.code-workspace", workspace_text(entries))
        write_text(self.host / "integration.toml", manifest_text(pins))
        commit_all(self.host, "Drop Core")
        evidence, report = self.collect(Scenario.SIBLING)
        self.assertEqual(evidence.status, SmokeStatus.FAILED)
        self.assertIsNone(report["repository"])
        self.assertEqual(
            report["problems"][-1]["message"],
            "the manifest pins no github.com/OpenTLV/opentlv, so the smoke has no "
            "Core source",
        )

    def test_invalid_manifest_fails_without_a_repository(self) -> None:
        pins = [dict(item) for item in VALID_PINS]
        pins[1]["revision"] = "main"
        write_text(self.host / "integration.toml", manifest_text(pins))
        commit_all(self.host, "Pin a branch")
        evidence, report = self.collect(Scenario.SIBLING)
        self.assertEqual(evidence.status, SmokeStatus.FAILED)
        self.assertIsNone(report["repository"])
        self.assertEqual(report["problems"][0]["source"], "integration.toml")
        self.assertEqual(
            report["workspace"]["revision"],
            run_git("rev-parse", "HEAD", cwd=self.host).strip(),
        )


class CoreComponentTest(unittest.TestCase):
    def component(self, owner: str, name: str, directory: str) -> Component:
        repository = Repository("github.com", owner, name, directory)
        return Component(repository, "2" * 40, "https://example.invalid")

    def test_core_is_found_by_identity_in_any_case(self) -> None:
        other = self.component("OpenTLV", ".github", ".github")
        core = self.component("opentlv", "OpenTLV", "core")
        self.assertIs(core_smoke.core_component((other, core)), core)

    def test_no_core_pin_gives_none(self) -> None:
        other = self.component("OpenTLV", "opentlv-other", "opentlv")
        self.assertIsNone(core_smoke.core_component((other,)))
        self.assertIsNone(core_smoke.core_component(()))


class SmokeRedactorTest(unittest.TestCase):
    def test_replaces_the_smoke_directory_in_both_separators(self) -> None:
        base = Path(tempfile.gettempdir()).resolve().parent
        work = base / "opentlv-core-smoke-abc"
        evidence = mock.Mock(
            host=base / "host", directory=base / "checkouts", temporary=None, work=work
        )
        redact = core_smoke.smoke_redactor(evidence)
        native = os.path.join(str(work), "install")
        self.assertEqual(redact(native), os.path.join("<smoke>", "install"))
        # A longer name that starts with the path is a different directory.
        self.assertTrue(redact(f"{work}-x").endswith(f"{work.name}-x"))
        # CMake writes Windows paths with /, which are replaced as well.
        self.assertEqual(redact(f"{work.as_posix()}/build"), "<smoke>/build")


if __name__ == "__main__":
    unittest.main()
