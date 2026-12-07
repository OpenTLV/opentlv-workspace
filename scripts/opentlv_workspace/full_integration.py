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

Full integration runs nothing from a managed repository, so its coverage
of every pinned repository is checkout provenance only. The result states
it for each repository, with the scenarios that verified the checkout and
the runtime contract of :mod:`opentlv_workspace.coverage`. A pinned
repository without a known contract fails the run, so checkout-only
coverage is never mistaken for runtime coverage.

The orchestration changes no checkout. It removes and expects only the
reports in its output directory; the check that it runs only inspects the
sibling checkouts, and removes the temporary checkouts of the remote
scenario before it exits.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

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

# The documented exit statuses of the check that come with a report.
_PASSED_EXIT = 0
_FAILED_EXIT = 1

_SHA = re.compile(r"[0-9a-f]{40}")

# The check names of a report, in their documented order.
_WORKSPACE_CHECK_NAMES = tuple(check.value for check in WORKSPACE_CHECKS)
_REPOSITORY_CHECK_NAMES = tuple(check.value for check in Check)
_OUTCOMES = frozenset(outcome.value for outcome in Outcome)

# The pinned repositories of a run, in inventory order: the inventory
# directory, the repository identity, and the pinned revision of each.
Pins = tuple[tuple[str, str, str], ...]


class ScenarioOutcome(StrEnum):
    """What full integration concluded about one scenario."""

    PASSED = "passed"
    FAILED = "failed"
    REJECTED = "rejected"


@dataclass(frozen=True)
class ScenarioResult:
    """The run of one scenario and the evidence it left.

    ``returncode`` is the exit status of the check, or ``None`` if it was
    not run. ``report`` is the parsed report if one was written and could
    be read. ``problems`` lists why the evidence was rejected; a scenario
    with no problems has a report whose status matches its exit status.
    """

    scenario: Scenario
    report_path: Path
    returncode: int | None
    report: dict[str, Any] | None
    problems: tuple[str, ...] = ()

    @property
    def outcome(self) -> ScenarioOutcome:
        """Passed or failed as the report says, or rejected evidence."""
        if self.problems or self.report is None:
            return ScenarioOutcome.REJECTED
        if self.returncode == _PASSED_EXIT:
            return ScenarioOutcome.PASSED
        return ScenarioOutcome.FAILED


@dataclass(frozen=True)
class RepositoryCoverage:
    """What full integration established about one pinned repository.

    Full integration runs nothing from a checkout, so its coverage of every
    repository is checkout provenance only. ``verified`` lists, in scenario
    order, the scenarios whose accepted report verified the checkout at
    the pinned commit. ``contract`` is the runtime contract of the
    repository, or ``None`` if it is not classified.
    """

    directory: str
    repository: str
    revision: str
    contract: RuntimeContract | None
    verified: tuple[Scenario, ...]

    @property
    def complete(self) -> bool:
        """Whether every scenario verified the checkout of a known contract."""
        return self.contract is not None and self.verified == SCENARIOS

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
            runtime = (
                "runtime coverage only from a passed Core smoke, which full "
                "integration does not run"
            )
        else:
            runtime = "no known runtime contract"
        return f"checkout-only, verified in {verified}; {runtime}"


@dataclass(frozen=True)
class FullResult:
    """The results of every scenario and the problems found across them.

    ``coverage`` holds one entry per pinned repository, in inventory order,
    and is empty if the pins cannot be resolved.
    """

    scenarios: tuple[ScenarioResult, ...]
    problems: tuple[str, ...]
    coverage: tuple[RepositoryCoverage, ...] = ()

    @property
    def passed(self) -> bool:
        """Whether every scenario ran and passed, and their reports agree.

        Every pinned repository must also have a known runtime contract and
        a checkout that both scenarios verified.
        """
        return (
            not self.problems
            and tuple(result.scenario for result in self.scenarios) == SCENARIOS
            and all(
                result.outcome is ScenarioOutcome.PASSED for result in self.scenarios
            )
            and bool(self.coverage)
            and all(item.complete for item in self.coverage)
        )


def report_path(output: Path, scenario: Scenario) -> Path:
    """Return where the report of ``scenario`` is written in ``output``."""
    return output / f"{scenario.value}.json"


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
    command = [sys.executable]
    if sys.flags.dont_write_bytecode:
        command.append("-B")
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


def run_full_integration(
    root: Path,
    output: Path,
    transport: Transport = DEFAULT_TRANSPORT,
    *,
    git: Path | None = None,
    script: Path = CHECK_SCRIPT,
    announce: Callable[[Scenario], None] | None = None,
) -> FullResult:
    """Run every scenario in order and check the evidence of all of them.

    The expected pins are read from the host checkout ``root`` before the
    first scenario runs. If they cannot be resolved, the scenarios still
    run and leave their reports, but no report can pass. ``announce`` is
    called with each scenario before its check starts, so that a caller can
    label the output of the check, which goes to the standard output and
    standard error of this process. A failed scenario never stops the
    scenarios after it.
    """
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
    problems.extend(compare_scenarios(results))
    coverage, unclassified = repository_coverage(pins, results)
    problems.extend(unclassified)
    return FullResult(tuple(results), tuple(problems), coverage)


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
    try:
        path.unlink(missing_ok=True)
    except OSError as error:
        return ScenarioResult(
            scenario,
            path,
            None,
            None,
            (
                f"{path}: the report of an earlier run cannot be removed: "
                f"{_reason(error)}; the scenario was not run",
            ),
        )
    command = check_command(scenario, root, path, transport, git=git, script=script)
    try:
        completed = subprocess.run(command, stdin=subprocess.DEVNULL, check=False)
    except OSError as error:
        return ScenarioResult(
            scenario,
            path,
            None,
            None,
            (f"{script}: the check cannot be started: {_reason(error)}",),
        )
    returncode = completed.returncode
    report, problem = read_report(path)
    if report is None:
        return ScenarioResult(
            scenario,
            path,
            returncode,
            None,
            (f"{path}: {problem}; the check exited with status {returncode}",),
        )
    problems = [
        f"{path}: {item}"
        for item in report_problems(report, scenario, returncode, pins)
    ]
    return ScenarioResult(scenario, path, returncode, report, tuple(problems))


def read_report(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    """Return the JSON object in ``path``, or ``None`` and the reason."""
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None, "no report was written"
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


def repository_coverage(
    pins: Pins | None, results: Sequence[ScenarioResult]
) -> tuple[tuple[RepositoryCoverage, ...], list[str]]:
    """Return the coverage of each of ``pins`` and the unclassified ones.

    A scenario counts as verifying a checkout only if its report was
    accepted and its entry for the repository is verified, with every check
    passed and the pinned repository and revision found. A repository
    without a known runtime contract is a problem, because its coverage
    cannot be stated. With ``None``, the pins are unknown and the result
    is empty.
    """
    if pins is None:
        return (), []
    accepted = [
        result
        for result in results
        if result.report is not None and not result.problems
    ]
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
            RepositoryCoverage(directory, repository, revision, contract, verified)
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
    problems: list[str] = []
    workspace = report["workspace"]
    if workspace["status"] != EvidenceStatus.VERIFIED:
        problems.append(f"says passed, but the workspace is {workspace['status']}")
    problems.extend(_check_problems(workspace["checks"], "the workspace"))
    if not _is_sha(workspace["revision"]):
        problems.append("says passed, but records no workspace revision")
    entries = report["repositories"]
    if not entries:
        problems.append("says passed, but lists no pinned repository")
    for entry in entries:
        problems.extend(_check_problems(entry["checks"], entry["directory"]))
        if entry["status"] != EvidenceStatus.VERIFIED:
            problems.append(
                f"says passed, but {entry['directory']} is {entry['status']}"
            )
        elif entry["actual"] != entry["expected"]:
            problems.append(
                f"says passed, but the actual repository or revision of "
                f"{entry['directory']} is not the pinned one"
            )
    if report["problems"]:
        problems.append(f"says passed, but lists {len(report['problems'])} problem(s)")
    return problems


def _check_problems(checks: dict[str, str], subject: str) -> list[str]:
    return [
        f"says passed, but the {name} check of {subject} is {outcome}"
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
    workspace = report.get("workspace")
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
    entries = report.get("repositories")
    if not isinstance(entries, list):
        return "repositories is not a list"
    for index, entry in enumerate(entries):
        name = f"repositories[{index}]"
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
        if not isinstance(expected["repository"], str) or not _is_sha(
            expected["revision"]
        ):
            return f"{name}.expected does not name a pinned commit"
    if not isinstance(report.get("problems"), list):
        return "problems is not a list"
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


def _is_version(value: object) -> bool:
    # bool is a subclass of int, and true must not pass for version 1.
    return type(value) is int and value == SCHEMA_VERSION


def _is_sha(value: object) -> bool:
    return isinstance(value, str) and _SHA.fullmatch(value) is not None


def _reason(error: OSError) -> str:
    return error.strerror or str(error)
