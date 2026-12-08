# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Run both pinned integration scenarios and check the evidence they leave.

Full integration runs ``scripts/check_integration.py`` once for each
checkout scenario, sibling first and remote second, as described in the
"Full integration" section of docs/integration.md. Each scenario runs in
its own process and writes its own report into one output directory, so a
failure in one scenario never changes the outcome or the report of the
other.

The evidence fails closed. A scenario passes only if its check exited with
status 0 and wrote a new provenance report that says it passed and agrees
with itself: every check of the workspace and of every repository passed.
A report left by an earlier run is removed before the scenario runs, so a
check that writes no report is never credited with an old one. Each report
must list exactly the repositories and revisions that the host's
inventory and manifest pin, read before the first scenario runs, so two
reports that miss the same repository cannot pass by agreeing. The reports
of both scenarios must also record the same workspace revision.

On request, the Core smoke of ``scripts/run_core_smoke.py`` runs after
both scenarios, in one chosen scenario, and its report is checked in the
same way: it must be new, follow the smoke report format, agree with the
exit status of the smoke, the manifest, and the workspace revision of the
scenarios, and say passed for the run to pass. An unavailable smoke never
passes.

Full integration runs nothing from a managed repository itself. The result
states the coverage of each pinned repository, with the scenarios that
verified the checkout and the runtime contract of
:mod:`opentlv_workspace.coverage`: checkout provenance only, unless the
repository's runtime contract is the Core smoke and an accepted smoke
passed. A pinned repository without a known contract fails the run, so
checkout-only coverage is never mistaken for runtime coverage.

The orchestration changes no checkout. It removes and expects only the
reports in its output directory; the check that it runs only inspects the
sibling checkouts, and removes the temporary checkouts of the remote
scenario before it exits. The smoke only reads the Core checkout.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from opentlv_workspace.core_smoke import (
    CMAKE_SOURCE,
    CORE_IDENTITY,
    SmokeStatus,
    Step,
)
from opentlv_workspace.core_smoke import SCHEMA as SMOKE_SCHEMA
from opentlv_workspace.core_smoke import SCHEMA_VERSION as SMOKE_SCHEMA_VERSION
from opentlv_workspace.coverage import (
    COVERAGE_SOURCE,
    RuntimeContract,
    runtime_contract,
)
from opentlv_workspace.inventory import INVENTORY_FILE, read_inventory
from opentlv_workspace.manifest import MANIFEST_FILE, read_manifest
from opentlv_workspace.provenance import (
    SCHEMA,
    SCHEMA_VERSION,
    WORKSPACE_CHECKS,
    EvidenceStatus,
    RunStatus,
)
from opentlv_workspace.remotes import DEFAULT_TRANSPORT, Transport
from opentlv_workspace.selection import Scenario, pair_pins
from opentlv_workspace.verification import Check, Outcome

# The scenarios in the order they run.
SCENARIOS = (Scenario.SIBLING, Scenario.REMOTE)

# The default output directory, relative to the host checkout.
OUTPUT_DIRECTORY = Path("build") / "integration" / "full"

# The check that each scenario runs.
CHECK_SCRIPT = Path(__file__).resolve().parent.parent / "check_integration.py"

# The Core smoke, and where it writes its report and logs in the output
# directory.
SMOKE_SCRIPT = Path(__file__).resolve().parent.parent / "run_core_smoke.py"
SMOKE_DIRECTORY = "core-smoke"
SMOKE_REPORT = "report.json"

# Why a report cannot be read when the run left none.
NO_REPORT = "no report was written"

# The documented exit statuses of the check that come with a report.
_PASSED_EXIT = 0
_FAILED_EXIT = 1

# The documented exit statuses of the smoke that come with a report, and
# the status that its report must then record.
_SMOKE_STATUSES = {
    0: SmokeStatus.PASSED,
    1: SmokeStatus.FAILED,
    3: SmokeStatus.UNAVAILABLE,
}

_SHA = re.compile(r"[0-9a-f]{40}")

# The check names of a report, in their documented order.
_WORKSPACE_CHECK_NAMES = tuple(check.value for check in WORKSPACE_CHECKS)
_REPOSITORY_CHECK_NAMES = tuple(check.value for check in Check)
_STEP_NAMES = tuple(step.value for step in Step)
_OUTCOMES = frozenset(outcome.value for outcome in Outcome)

# The pinned repositories of a run, in inventory order: the inventory
# directory, the repository identity, and the pinned revision of each.
Pins = tuple[tuple[str, str, str], ...]


class ScenarioOutcome(StrEnum):
    """What full integration concluded about one scenario."""

    PASSED = "passed"
    FAILED = "failed"
    REJECTED = "rejected"


class SmokeOutcome(StrEnum):
    """What full integration concluded about the Core smoke."""

    PASSED = "passed"
    FAILED = "failed"
    UNAVAILABLE = "unavailable"
    REJECTED = "rejected"
    NOT_REQUESTED = "not-requested"


class CoverageClass(StrEnum):
    """The coverage that a run gives one pinned repository."""

    # Both scenarios verified the checkout, and an accepted Core smoke
    # passed on it.
    RUNTIME = "runtime"
    # Both scenarios verified the checkout, and nothing from it ran or
    # passed.
    CHECKOUT_ONLY = "checkout-only"
    # A scenario did not verify the checkout, so the run gives no coverage.
    INCOMPLETE = "incomplete"


@dataclass(frozen=True)
class ScenarioResult:
    """The run of one scenario and the evidence it left.

    ``returncode`` is the exit status of the check, or ``None`` if it was
    not run. ``report`` is the parsed report if one was written and could
    be read. ``problems`` lists why the evidence was rejected; a scenario
    with no problems has a report whose status matches its exit status.
    ``duration`` is how long the check ran, in seconds, or ``None`` if it
    did not start. ``written`` tells whether a report was found when it was
    read after the check, also one that could not be parsed.
    """

    scenario: Scenario
    report_path: Path
    returncode: int | None
    report: dict[str, Any] | None
    problems: tuple[str, ...] = ()
    duration: float | None = None
    written: bool = False

    @property
    def accepted(self) -> bool:
        """Whether the report can be used as evidence."""
        return self.report is not None and not self.problems

    @property
    def report_written(self) -> bool:
        """Whether the run left a report, as found when it was read.

        A parsed report was written. The file system is not checked again,
        so a later change to it cannot change the result.
        """
        return self.written or self.report is not None

    @property
    def outcome(self) -> ScenarioOutcome:
        """Passed or failed as the report says, or rejected evidence."""
        if not self.accepted:
            return ScenarioOutcome.REJECTED
        if self.returncode == _PASSED_EXIT:
            return ScenarioOutcome.PASSED
        return ScenarioOutcome.FAILED


@dataclass(frozen=True)
class SmokeResult:
    """The run of the Core smoke and the evidence it left.

    The fields mean the same as in :class:`ScenarioResult`, for the smoke
    of ``scenario``.
    """

    scenario: Scenario
    report_path: Path
    returncode: int | None
    report: dict[str, Any] | None
    problems: tuple[str, ...] = ()
    duration: float | None = None
    written: bool = False

    @property
    def accepted(self) -> bool:
        """Whether the report can be used as evidence."""
        return self.report is not None and not self.problems

    @property
    def report_written(self) -> bool:
        """Whether the run left a report, as found when it was read.

        A parsed report was written. The file system is not checked again,
        so a later change to it cannot change the result.
        """
        return self.written or self.report is not None

    @property
    def outcome(self) -> SmokeOutcome:
        """Passed, failed, or unavailable as the report says, or rejected."""
        if not self.accepted or self.report is None:
            return SmokeOutcome.REJECTED
        return SmokeOutcome(self.report["status"])


@dataclass(frozen=True)
class RepositoryCoverage:
    """What full integration established about one pinned repository.

    ``verified`` lists, in scenario order, the scenarios whose accepted
    report verified the checkout at the pinned commit. ``contract`` is the
    runtime contract of the repository, or ``None`` if it is not
    classified. ``smoke`` is the outcome of the Core smoke of the run,
    which gives runtime coverage only to a repository whose contract is the
    Core smoke.
    """

    directory: str
    repository: str
    revision: str
    contract: RuntimeContract | None
    verified: tuple[Scenario, ...]
    smoke: SmokeOutcome = SmokeOutcome.NOT_REQUESTED

    @property
    def complete(self) -> bool:
        """Whether every scenario verified the checkout of a known contract."""
        return self.contract is not None and self.verified == SCENARIOS

    @property
    def classification(self) -> CoverageClass:
        """Runtime, checkout-only, or incomplete coverage."""
        if self.verified != SCENARIOS:
            return CoverageClass.INCOMPLETE
        if (
            self.contract is RuntimeContract.CORE_SMOKE
            and self.smoke is SmokeOutcome.PASSED
        ):
            return CoverageClass.RUNTIME
        return CoverageClass.CHECKOUT_ONLY

    @property
    def summary(self) -> str:
        """Describe the coverage of the repository in one line."""
        if self.verified == SCENARIOS:
            verified = " and ".join(scenario.value for scenario in SCENARIOS)
        elif self.verified:
            missing = [item for item in SCENARIOS if item not in self.verified]
            verified = (
                f"{' and '.join(item.value for item in self.verified)} only, "
                f"not in {' and '.join(item.value for item in missing)}"
            )
        else:
            verified = "no scenario"
        if self.contract is RuntimeContract.NONE:
            runtime = "no runtime contract, so nothing from it is ever run"
        elif self.contract is RuntimeContract.CORE_SMOKE:
            runtime = _SMOKE_SUMMARIES[self.smoke]
        else:
            runtime = "no known runtime contract"
        return f"{self.classification.value}: verified in {verified}; {runtime}"


_SMOKE_SUMMARIES = {
    SmokeOutcome.PASSED: "the Core smoke passed",
    SmokeOutcome.FAILED: "no runtime coverage, because the Core smoke failed",
    SmokeOutcome.UNAVAILABLE: (
        "no runtime coverage, because the Core smoke was unavailable"
    ),
    SmokeOutcome.REJECTED: (
        "no runtime coverage, because the evidence of the Core smoke was rejected"
    ),
    SmokeOutcome.NOT_REQUESTED: (
        "no runtime coverage, because the Core smoke was not requested"
    ),
}


@dataclass(frozen=True)
class FullResult:
    """The results of every scenario and the problems found across them.

    ``coverage`` holds one entry per pinned repository, in inventory order,
    and is empty if the pins cannot be resolved. ``smoke`` is the result of
    the Core smoke, or ``None`` if it was not requested. ``duration`` is how
    long the whole run took, in seconds.
    """

    scenarios: tuple[ScenarioResult, ...]
    problems: tuple[str, ...]
    coverage: tuple[RepositoryCoverage, ...] = ()
    smoke: SmokeResult | None = None
    duration: float | None = None

    @property
    def smoke_outcome(self) -> SmokeOutcome:
        """The outcome of the Core smoke, or not requested."""
        if self.smoke is None:
            return SmokeOutcome.NOT_REQUESTED
        return self.smoke.outcome

    @property
    def passed(self) -> bool:
        """Whether every scenario ran and passed, and their reports agree.

        Every pinned repository must also have a known runtime contract and
        a checkout that both scenarios verified, and a requested Core smoke
        must have passed.
        """
        return (
            not self.problems
            and tuple(result.scenario for result in self.scenarios) == SCENARIOS
            and all(
                result.outcome is ScenarioOutcome.PASSED for result in self.scenarios
            )
            and bool(self.coverage)
            and all(item.complete for item in self.coverage)
            and self.smoke_outcome in (SmokeOutcome.PASSED, SmokeOutcome.NOT_REQUESTED)
        )


def report_path(output: Path, scenario: Scenario) -> Path:
    """Return where the report of ``scenario`` is written in ``output``."""
    return output / f"{scenario.value}.json"


def smoke_report_path(output: Path) -> Path:
    """Return where the report of the Core smoke is written in ``output``."""
    return output / SMOKE_DIRECTORY / SMOKE_REPORT


def remove_report(path: Path) -> None:
    """Remove the report of an earlier run at ``path``, if there is one.

    A path whose parent is missing or is not a directory holds no report,
    so there is nothing to remove; POSIX systems report the second case
    as :class:`NotADirectoryError` and Windows as
    :class:`FileNotFoundError`. Any other error is raised, because a report
    that cannot be removed could not be told apart from a new one.
    """
    try:
        path.unlink()
    except (FileNotFoundError, NotADirectoryError):
        pass


def check_command(
    scenario: Scenario,
    root: Path,
    report: Path,
    transport: Transport = DEFAULT_TRANSPORT,
    *,
    git: Path | None = None,
    script: Path = CHECK_SCRIPT,
) -> list[str]:
    """Return the command that checks ``scenario`` and writes ``report``.

    The check runs with the current interpreter and, if it was started
    with ``-B``, also without writing bytecode caches.
    """
    command = _interpreter()
    command.extend(
        [
            str(script),
            scenario.value,
            "--root",
            str(root),
            "--transport",
            transport.value,
            "--report",
            str(report),
        ]
    )
    if git is not None:
        command.extend(["--git", str(git)])
    return command


def smoke_command(
    scenario: Scenario,
    root: Path,
    output: Path,
    transport: Transport = DEFAULT_TRANSPORT,
    *,
    git: Path | None = None,
    cmake: Path | None = None,
    script: Path = SMOKE_SCRIPT,
) -> list[str]:
    """Return the command that runs the Core smoke of ``scenario``.

    The smoke writes its report and logs into the ``core-smoke`` directory
    of ``output``, and runs with the interpreter of :func:`check_command`.
    """
    command = _interpreter()
    command.extend(
        [
            str(script),
            scenario.value,
            "--root",
            str(root),
            "--transport",
            transport.value,
            "--output",
            str(output / SMOKE_DIRECTORY),
        ]
    )
    if git is not None:
        command.extend(["--git", str(git)])
    if cmake is not None:
        command.extend(["--cmake", str(cmake)])
    return command


def run_full_integration(
    root: Path,
    output: Path,
    transport: Transport = DEFAULT_TRANSPORT,
    *,
    git: Path | None = None,
    script: Path = CHECK_SCRIPT,
    announce: Callable[[Scenario], None] | None = None,
    core_smoke: Scenario | None = None,
    cmake: Path | None = None,
    smoke_script: Path = SMOKE_SCRIPT,
    announce_smoke: Callable[[Scenario], None] | None = None,
) -> FullResult:
    """Run every scenario in order and check the evidence of all of them.

    The expected pins are read from the host checkout ``root`` before the
    first scenario runs. If they cannot be resolved, the scenarios still
    run and leave their reports, but no report can pass. ``announce`` is
    called with each scenario before its check starts, so that a caller can
    label the output of the check, which goes to the standard output and
    standard error of this process. A failed scenario never stops the
    scenarios after it.

    With ``core_smoke``, the Core smoke of that scenario runs after the
    scenarios, also if they failed, with ``cmake`` as its CMake, and
    ``announce_smoke`` is called before it starts.
    """
    started = time.monotonic()
    pins, problems = read_pins(root)
    results = []
    for scenario in SCENARIOS:
        if announce is not None:
            announce(scenario)
        results.append(
            run_scenario(
                scenario, root, output, pins, transport, git=git, script=script
            )
        )
    smoke = None
    if core_smoke is not None:
        if announce_smoke is not None:
            announce_smoke(core_smoke)
        smoke = run_smoke(
            core_smoke,
            root,
            output,
            pins,
            transport,
            git=git,
            cmake=cmake,
            script=smoke_script,
        )
    problems.extend(compare_scenarios(results))
    problems.extend(compare_smoke(results, smoke))
    coverage, unclassified = repository_coverage(pins, results, smoke)
    problems.extend(unclassified)
    return FullResult(
        tuple(results),
        tuple(problems),
        coverage,
        smoke,
        time.monotonic() - started,
    )


def read_pins(root: Path) -> tuple[Pins | None, list[str]]:
    """Return the pins of the host checkout ``root``, or ``None`` and why not.

    The inventory and the manifest are read and validated as the check
    reads them, so the result names the repositories and revisions that a
    complete report must list, in the same order. Nothing is changed.
    """
    host = root.resolve()
    inventory = read_inventory(
        host / INVENTORY_FILE, source=INVENTORY_FILE, host_directory=host.name
    )
    manifest = read_manifest(
        host / MANIFEST_FILE,
        inventory.repositories if inventory.valid else None,
        source=MANIFEST_FILE,
    )
    diagnostics = [*inventory.diagnostics, *manifest.diagnostics]
    if diagnostics:
        return None, [
            f"the pinned repositories cannot be resolved, so no report can pass: {item}"
            for item in diagnostics
        ]
    components = pair_pins(inventory.repositories, manifest.pins, DEFAULT_TRANSPORT)
    pins = tuple(
        (
            component.repository.directory,
            component.repository.identity,
            component.revision,
        )
        for component in components
    )
    return pins, []


def run_scenario(
    scenario: Scenario,
    root: Path,
    output: Path,
    pins: Pins | None,
    transport: Transport = DEFAULT_TRANSPORT,
    *,
    git: Path | None = None,
    script: Path = CHECK_SCRIPT,
) -> ScenarioResult:
    """Check ``scenario`` and read the report it writes into ``output``.

    The report is checked against ``pins``, as :func:`report_problems`
    describes. A report from an earlier run is removed first. If it cannot be
    removed, the check does not run, because the old report could not be
    told apart from a new one.
    """
    path = report_path(output, scenario)
    command = check_command(scenario, root, path, transport, git=git, script=script)
    run = _run_evidence(command, path, "check", "scenario", script)
    problems = run.problems
    if run.report is not None and run.returncode is not None:
        problems = report_problems(run.report, scenario, run.returncode, pins)
    return ScenarioResult(
        scenario,
        path,
        run.returncode,
        run.report,
        tuple(problems),
        run.duration,
        run.written,
    )


def run_smoke(
    scenario: Scenario,
    root: Path,
    output: Path,
    pins: Pins | None,
    transport: Transport = DEFAULT_TRANSPORT,
    *,
    git: Path | None = None,
    cmake: Path | None = None,
    script: Path = SMOKE_SCRIPT,
) -> SmokeResult:
    """Run the Core smoke of ``scenario`` and read the report it writes.

    The report is checked against ``pins``, as :func:`smoke_problems`
    describes. As in :func:`run_scenario`, a report from an earlier run is
    removed first, and the smoke does not run if it cannot be removed.
    """
    path = smoke_report_path(output)
    command = smoke_command(
        scenario, root, output, transport, git=git, cmake=cmake, script=script
    )
    run = _run_evidence(command, path, "smoke", "smoke", script)
    problems = run.problems
    if run.report is not None and run.returncode is not None:
        problems = smoke_problems(run.report, scenario, run.returncode, pins)
    return SmokeResult(
        scenario,
        path,
        run.returncode,
        run.report,
        tuple(problems),
        run.duration,
        run.written,
    )


@dataclass(frozen=True)
class _Run:
    """What running a check or the smoke left, before its report is judged.

    ``returncode`` is ``None`` if the command did not run. ``report`` is
    ``None`` if none can be read, and ``problems`` says why the evidence is
    rejected so far. ``duration`` is how long the command ran, in seconds,
    and ``written`` whether a report was found when it was read.
    """

    returncode: int | None
    report: dict[str, Any] | None
    problems: list[str]
    duration: float | None = None
    written: bool = False


def _run_evidence(
    command: list[str], path: Path, name: str, subject: str, script: Path
) -> _Run:
    """Remove the old report at ``path``, run ``command``, and read the new one.

    ``name`` names the command, ``subject`` what it checks, and ``script``
    the script that it runs, in the problems. The problems never name
    ``path``, which a caller reports with them.
    """
    try:
        remove_report(path)
    except OSError as error:
        return _Run(
            None,
            None,
            [
                f"the report of an earlier run cannot be removed: "
                f"{_reason(error)}; the {subject} was not run"
            ],
        )
    started = time.monotonic()
    try:
        completed = subprocess.run(command, stdin=subprocess.DEVNULL, check=False)
    except OSError as error:
        return _Run(
            None, None, [f"the {name} {script} cannot be started: {_reason(error)}"]
        )
    duration = time.monotonic() - started
    returncode = completed.returncode
    report, problem = read_report(path)
    if report is None:
        return _Run(
            returncode,
            None,
            [f"{problem}; the {name} exited with status {returncode}"],
            duration,
            problem != NO_REPORT,
        )
    return _Run(returncode, report, [], duration, True)


def read_report(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    """Return the JSON object in ``path``, or ``None`` and the reason.

    The reason is :data:`NO_REPORT` exactly when there is no file at
    ``path``.
    """
    try:
        data = path.read_bytes()
    except (FileNotFoundError, NotADirectoryError):
        # As in remove_report(), no file can exist below a non-directory.
        return None, NO_REPORT
    except OSError as error:
        return None, f"the report cannot be read: {_reason(error)}"
    try:
        report = json.loads(data.decode("utf-8"))
    except ValueError:
        return None, "the report is not UTF-8 encoded JSON"
    if not isinstance(report, dict):
        return None, "the report is not a JSON object"
    return report, None


def report_problems(
    report: dict[str, Any], scenario: Scenario, returncode: int, pins: Pins | None
) -> list[str]:
    """Return why ``report`` is not trustworthy evidence of ``scenario``.

    The report must be a provenance report of the supported version for
    ``scenario``, and its status must match ``returncode``. A report that
    says it passed must show every check of the workspace and of every
    pinned repository as passed, and must list exactly ``pins``; with
    ``None``, the pins are unknown and no report can pass. A report that
    says it failed may list no repository, because the check lists none
    when it cannot resolve its plan, but must otherwise list exactly
    ``pins`` as well. An empty list means the report can be used.
    """
    if report.get("schema") != SCHEMA or not _is_version(report.get("schema_version")):
        return [f"is not an {SCHEMA} report of version {SCHEMA_VERSION}"]
    malformed = _shape_problem(report)
    if malformed is not None:
        return [f"is malformed: {malformed}"]

    problems: list[str] = []
    status = report["status"]
    if report["scenario"] != scenario.value:
        problems.append(
            f"records the {report['scenario']!r} scenario, not {scenario.value!r}"
        )
    if returncode not in (_PASSED_EXIT, _FAILED_EXIT):
        problems.append(f"the check exited with the unexpected status {returncode}")
    elif (returncode == _PASSED_EXIT) != (status == RunStatus.PASSED):
        problems.append(f"says {status}, but the check exited with status {returncode}")
    if status == RunStatus.PASSED:
        problems.extend(_passed_problems(report))
        if pins is None:
            problems.append(
                "says passed, but the pinned repositories of the host checkout "
                "cannot be resolved"
            )
    elif status == RunStatus.FAILED:
        if not report["problems"]:
            problems.append("says failed, but lists no problem")
    else:
        problems.append(f"has the unknown status {status!r}")
    if pins is not None and (status == RunStatus.PASSED or report["repositories"]):
        problems.extend(_pin_problems(_pins(report), pins))
    return problems


def compare_scenarios(results: Sequence[ScenarioResult]) -> list[str]:
    """Return how the usable reports of ``results`` disagree.

    Both scenarios run from the same workspace revision against the same
    pins, so their reports must record the same workspace revision and the
    same pinned repositories, whatever else they found.
    """
    usable = [
        result
        for result in results
        if result.report is not None and not result.problems
    ]
    if len(usable) < 2:
        return []
    problems: list[str] = []
    revisions = {
        result.scenario.value: result.report["workspace"]["revision"]
        for result in usable
        if result.report is not None
    }
    if len(set(revisions.values())) > 1:
        found = ", ".join(
            f"{name} {revision or 'none'}" for name, revision in revisions.items()
        )
        problems.append(f"the scenarios record different workspace revisions ({found})")
    pins = {result.scenario.value: _pins(result.report) for result in usable}
    if len(set(pins.values())) > 1:
        problems.append(
            "the scenarios record different pinned repositories or revisions"
        )
    return problems


def smoke_problems(
    report: dict[str, Any], scenario: Scenario, returncode: int, pins: Pins | None
) -> list[str]:
    """Return why ``report`` is not trustworthy evidence of the Core smoke.

    The report must be a Core smoke report of the supported version for
    ``scenario``, and its status must match ``returncode``: ``0`` passed,
    ``1`` failed, and ``3`` unavailable. A report that says passed must
    show the workspace and the Core checkout verified at the pin, every
    step passed, the checkout unchanged, and no problem. A report that says
    unavailable must show the same verified evidence, no step run, and the
    unusable CMake as its only problem. A report that says failed must list
    a problem. A Core checkout that the report records must be the Core pin
    of ``pins``; with ``None``, the pins are unknown and only a failed
    report can be used. An empty list means the report can be used.
    """
    if report.get("schema") != SMOKE_SCHEMA or not _is_version(
        report.get("schema_version"), SMOKE_SCHEMA_VERSION
    ):
        return [f"is not an {SMOKE_SCHEMA} report of version {SMOKE_SCHEMA_VERSION}"]
    malformed = _smoke_shape_problem(report)
    if malformed is not None:
        return [f"is malformed: {malformed}"]

    problems: list[str] = []
    status = report["status"]
    if report["scenario"] != scenario.value:
        problems.append(
            f"records the {report['scenario']!r} scenario, not {scenario.value!r}"
        )
    expected = _SMOKE_STATUSES.get(returncode)
    if expected is None:
        problems.append(f"the smoke exited with the unexpected status {returncode}")
    elif status != expected:
        problems.append(f"says {status}, but the smoke exited with status {returncode}")
    steps = report["steps"]
    unchanged = report["source_unchanged"]
    if status in (SmokeStatus.PASSED, SmokeStatus.UNAVAILABLE):
        problems.extend(_verified_smoke_problems(report, status))
        if pins is None:
            problems.append(
                f"says {status}, but the pinned repositories of the host checkout "
                "cannot be resolved"
            )
    if status == SmokeStatus.PASSED:
        problems.extend(
            f"says passed, but the {step['name']} step is {step['outcome']}"
            for step in steps
            if step["outcome"] != Outcome.PASSED
        )
        if unchanged is not True:
            problems.append(
                "says passed, but does not record the Core checkout as unchanged"
            )
        if report["problems"]:
            problems.append(
                f"says passed, but lists {len(report['problems'])} problem(s)"
            )
    elif status == SmokeStatus.UNAVAILABLE:
        ran = [step["name"] for step in steps if step["outcome"] != Outcome.NOT_RUN]
        if ran:
            problems.append(f"says unavailable, but ran {', '.join(ran)}")
        if unchanged is not None:
            problems.append(
                "says unavailable, but records whether the Core checkout changed"
            )
        if [item["source"] for item in report["problems"]] != [CMAKE_SOURCE]:
            problems.append(
                "says unavailable, but does not list the unusable CMake as its "
                "only problem"
            )
    elif status == SmokeStatus.FAILED:
        if not report["problems"]:
            problems.append("says failed, but lists no problem")
    else:
        problems.append(f"has the unknown status {status!r}")
    repository = report["repository"]
    if pins is not None and repository is not None:
        found = (
            repository["directory"],
            repository["expected"]["repository"],
            repository["expected"]["revision"],
        )
        core = core_pin(pins)
        if core is None:
            problems.append(
                f"builds {found[1]}, but {MANIFEST_FILE} pins no {CORE_IDENTITY}"
            )
        elif found != core:
            problems.append(
                f"expects another Core repository or revision than {MANIFEST_FILE}"
            )
    return problems


def compare_smoke(
    results: Sequence[ScenarioResult], smoke: SmokeResult | None
) -> list[str]:
    """Return how the usable smoke report disagrees with the scenarios.

    The smoke runs from the same workspace revision as the scenarios, so
    its report must record the workspace revision that their usable reports
    record. A smoke report left from another revision is thereby stale.
    """
    if smoke is None or smoke.report is None or not smoke.accepted:
        return []
    found = smoke.report["workspace"]["revision"]
    revisions = {
        result.report["workspace"]["revision"]
        for result in results
        if result.report is not None and result.accepted
    }
    if revisions and revisions != {found}:
        recorded = ", ".join(sorted(item or "none" for item in revisions))
        return [
            f"the Core smoke records the workspace revision {found or 'none'}, but "
            f"the scenarios record {recorded}"
        ]
    return []


def core_pin(pins: Pins) -> tuple[str, str, str] | None:
    """Return the pin of the Core repository among ``pins``, or ``None``."""
    for pin in pins:
        if pin[1].casefold() == CORE_IDENTITY.casefold():
            return pin
    return None


def repository_coverage(
    pins: Pins | None,
    results: Sequence[ScenarioResult],
    smoke: SmokeResult | None = None,
) -> tuple[tuple[RepositoryCoverage, ...], list[str]]:
    """Return the coverage of each of ``pins`` and the unclassified ones.

    A scenario counts as verifying a checkout only if its report was
    accepted and its entry for the repository is verified, with every check
    passed and the pinned repository and revision found. The outcome of
    ``smoke``, or not requested, is recorded for every repository; it gives
    runtime coverage only to the one whose contract is the Core smoke. A
    repository without a known runtime contract is a problem, because its
    coverage cannot be stated. With ``None``, the pins are unknown and the
    result is empty.
    """
    if pins is None:
        return (), []
    accepted = [
        result
        for result in results
        if result.report is not None and not result.problems
    ]
    outcome = SmokeOutcome.NOT_REQUESTED if smoke is None else smoke.outcome
    coverage = []
    problems = []
    for directory, repository, revision in pins:
        contract = runtime_contract(repository)
        if contract is None:
            problems.append(
                f"{repository} has no runtime contract in {COVERAGE_SOURCE}, so "
                "its coverage cannot be stated; classify it in the pull request "
                f"that adds it to {INVENTORY_FILE}"
            )
        verified = tuple(
            result.scenario
            for result in accepted
            if result.report is not None
            and _verifies(result.report, directory, repository, revision)
        )
        coverage.append(
            RepositoryCoverage(
                directory, repository, revision, contract, verified, outcome
            )
        )
    return tuple(coverage), problems


def _verifies(
    report: dict[str, Any], directory: str, repository: str, revision: str
) -> bool:
    """Return whether ``report`` verified the pinned checkout of ``directory``."""
    pinned = {"repository": repository, "revision": revision}
    return any(
        entry["directory"] == directory
        and entry["status"] == EvidenceStatus.VERIFIED
        and entry["expected"] == pinned
        and entry["actual"] == pinned
        and all(outcome == Outcome.PASSED for outcome in entry["checks"].values())
        for entry in report["repositories"]
    )


def _passed_problems(report: dict[str, Any]) -> list[str]:
    problems = _workspace_problems(report["workspace"], RunStatus.PASSED)
    entries = report["repositories"]
    if not entries:
        problems.append("says passed, but lists no pinned repository")
    for entry in entries:
        problems.extend(_entry_problems(entry, RunStatus.PASSED))
    if report["problems"]:
        problems.append(f"says passed, but lists {len(report['problems'])} problem(s)")
    return problems


def _verified_smoke_problems(report: dict[str, Any], status: str) -> list[str]:
    """Return why a smoke report that says ``status`` lacks verified evidence."""
    problems = _workspace_problems(report["workspace"], status)
    repository = report["repository"]
    if repository is None:
        problems.append(f"says {status}, but records no Core checkout")
    else:
        problems.extend(_entry_problems(repository, status))
    return problems


def _workspace_problems(workspace: dict[str, Any], status: str) -> list[str]:
    """Return why ``workspace`` is not verified, in a report that says ``status``."""
    problems: list[str] = []
    if workspace["status"] != EvidenceStatus.VERIFIED:
        problems.append(f"says {status}, but the workspace is {workspace['status']}")
    problems.extend(_check_problems(workspace["checks"], "the workspace", status))
    if not _is_sha(workspace["revision"]):
        problems.append(f"says {status}, but records no workspace revision")
    return problems


def _entry_problems(entry: dict[str, Any], status: str) -> list[str]:
    """Return why ``entry`` is not verified at its pin in a report of ``status``."""
    directory = entry["directory"]
    problems = _check_problems(entry["checks"], directory, status)
    if entry["status"] != EvidenceStatus.VERIFIED:
        problems.append(f"says {status}, but {directory} is {entry['status']}")
    elif entry["actual"] != entry["expected"]:
        problems.append(
            f"says {status}, but the actual repository or revision of "
            f"{directory} is not the pinned one"
        )
    return problems


def _check_problems(checks: dict[str, str], subject: str, status: str) -> list[str]:
    return [
        f"says {status}, but the {name} check of {subject} is {outcome}"
        for name, outcome in checks.items()
        if outcome != Outcome.PASSED
    ]


def _pin_problems(found: Pins, expected: Pins) -> list[str]:
    """Return how the pins that a report lists differ from ``expected``."""
    if found == expected:
        return []
    listed = {directory: rest for directory, *rest in found}
    pinned = {directory: rest for directory, *rest in expected}
    problems = []
    missing = [directory for directory in pinned if directory not in listed]
    if missing:
        problems.append(
            f"does not list {', '.join(missing)}, which {MANIFEST_FILE} pins"
        )
    extra = [directory for directory in listed if directory not in pinned]
    if extra:
        problems.append(f"lists {', '.join(extra)}, which {MANIFEST_FILE} does not pin")
    changed = [
        directory
        for directory in listed
        if directory in pinned and listed[directory] != pinned[directory]
    ]
    if changed:
        problems.append(
            f"expects another repository or revision than {MANIFEST_FILE} for "
            f"{', '.join(changed)}"
        )
    if not problems:
        problems.append(
            f"does not list the repositories of {MANIFEST_FILE} once each, in "
            "inventory order"
        )
    return problems


def _shape_problem(report: dict[str, Any]) -> str | None:
    """Return the first value that the checks above cannot read, if any."""
    for key in ("status", "scenario"):
        if not isinstance(report.get(key), str):
            return f"{key} is not a string"
    workspace = _workspace_shape_problem(report.get("workspace"))
    if workspace is not None:
        return workspace
    entries = report.get("repositories")
    if not isinstance(entries, list):
        return "repositories is not a list"
    for index, entry in enumerate(entries):
        malformed = _entry_shape_problem(entry, f"repositories[{index}]")
        if malformed is not None:
            return malformed
    return _problems_shape_problem(report.get("problems"))


def _smoke_shape_problem(report: dict[str, Any]) -> str | None:
    """Return the first value of a smoke report that cannot be read, if any."""
    for key in ("status", "scenario"):
        if not isinstance(report.get(key), str):
            return f"{key} is not a string"
    workspace = _workspace_shape_problem(report.get("workspace"))
    if workspace is not None:
        return workspace
    repository = report.get("repository")
    if repository is not None:
        malformed = _entry_shape_problem(repository, "repository")
        if malformed is not None:
            return malformed
    steps = report.get("steps")
    if not isinstance(steps, list) or len(steps) != len(_STEP_NAMES):
        return f"steps is not a list of the {len(_STEP_NAMES)} steps"
    for index, (step, name) in enumerate(zip(steps, _STEP_NAMES, strict=True)):
        if not isinstance(step, dict) or step.get("name") != name:
            return f"steps[{index}] is not the {name} step"
        outcome = step.get("outcome")
        if not isinstance(outcome, str) or outcome not in _OUTCOMES:
            return f"steps[{index}].outcome is not passed, failed, or not-run"
        exit_status = step.get("exit_status")
        if exit_status is not None and type(exit_status) is not int:
            return f"steps[{index}].exit_status is not null or an integer"
    unchanged = report.get("source_unchanged", "missing")
    if unchanged is not None and not isinstance(unchanged, bool):
        return "source_unchanged is not null or a boolean"
    return _problems_shape_problem(report.get("problems"))


def _workspace_shape_problem(workspace: object) -> str | None:
    if not isinstance(workspace, dict):
        return "workspace is not an object"
    if not isinstance(workspace.get("status"), str):
        return "workspace.status is not a string"
    checks = _checks_problem(workspace.get("checks"), _WORKSPACE_CHECK_NAMES)
    if checks is not None:
        return f"workspace.checks {checks}"
    revision = workspace.get("revision")
    if revision is not None and not _is_sha(revision):
        return "workspace.revision is not null or a full commit name"
    return None


def _entry_shape_problem(entry: object, name: str) -> str | None:
    if not isinstance(entry, dict):
        return f"{name} is not an object"
    for key in ("directory", "status"):
        if not isinstance(entry.get(key), str):
            return f"{name}.{key} is not a string"
    checks = _checks_problem(entry.get("checks"), _REPOSITORY_CHECK_NAMES)
    if checks is not None:
        return f"{name}.checks {checks}"
    for key in ("expected", "actual"):
        identity = entry.get(key)
        if not isinstance(identity, dict) or set(identity) != {
            "repository",
            "revision",
        }:
            return f"{name}.{key} is not a repository and a revision"
    expected = entry["expected"]
    if not isinstance(expected["repository"], str) or not _is_sha(expected["revision"]):
        return f"{name}.expected does not name a pinned commit"
    actual = entry["actual"]
    if actual["repository"] is not None and not isinstance(actual["repository"], str):
        return f"{name}.actual.repository is not null or a string"
    if actual["revision"] is not None and not _is_sha(actual["revision"]):
        return f"{name}.actual.revision is not null or a full commit name"
    return None


def _problems_shape_problem(problems: object) -> str | None:
    """Return why ``problems`` is not a list of documented problems, if it is not.

    Full integration copies the problems of an accepted report into its
    aggregated report, so each must be an object with a ``source`` and a
    ``message`` string, and a ``location`` string or ``null``.
    """
    if not isinstance(problems, list):
        return "problems is not a list"
    for index, item in enumerate(problems):
        if (
            not isinstance(item, dict)
            or set(item) != {"source", "location", "message"}
            or not isinstance(item["source"], str)
            or not isinstance(item["message"], str)
            or (item["location"] is not None and not isinstance(item["location"], str))
        ):
            return f"problems[{index}] is not a source, a location, and a message"
    return None


def _checks_problem(checks: object, names: tuple[str, ...]) -> str | None:
    if not isinstance(checks, dict) or tuple(checks) != names:
        return f"does not list the checks {', '.join(names)}, in this order"
    if any(
        not isinstance(outcome, str) or outcome not in _OUTCOMES
        for outcome in checks.values()
    ):
        return "has an outcome that is not passed, failed, or not-run"
    return None


def _pins(report: dict[str, Any] | None) -> Pins:
    if report is None:
        return ()
    return tuple(
        (
            entry["directory"],
            entry["expected"]["repository"],
            entry["expected"]["revision"],
        )
        for entry in report["repositories"]
    )


def _is_version(value: object, version: int = SCHEMA_VERSION) -> bool:
    # bool is a subclass of int, and true must not pass for version 1.
    return type(value) is int and value == version


def _interpreter() -> list[str]:
    """Return the current interpreter, with ``-B`` if it was started with it."""
    command = [sys.executable]
    if sys.flags.dont_write_bytecode:
        command.append("-B")
    return command


def _is_sha(value: object) -> bool:
    return isinstance(value, str) and _SHA.fullmatch(value) is not None


def _reason(error: OSError) -> str:
    return error.strerror or str(error)
