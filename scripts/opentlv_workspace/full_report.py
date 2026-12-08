# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Build the aggregated report of a full integration run.

The aggregated report combines the evidence that full integration judged,
the provenance report of each scenario and the optional Core smoke report,
into one JSON document, as defined in the "Aggregated report" section of
docs/integration.md. It records:

- the execution identity of the run: the workspace revision that the
  accepted evidence agrees on, the options, and the platform;
- one entry per run, sibling, remote, and the Core smoke, with its scope,
  outcome, exit status, and the path of its report;
- one entry per pinned repository with the pinned and the actual revision
  that each run found, the scenarios that verified its checkout, its runtime
  contract, and its coverage;
- the duration of every run and of the whole run;
- every problem, from the accepted reports and from full integration
  itself.

The report fails closed: it says passed only if the run passed, and then it
lists no problem. Only evidence that full integration accepted contributes
revisions and problems; a rejected report is named, never trusted.

Everything except ``durations_ms`` is deterministic: the same workspace
revision, checkouts, options, and platform give the same values. The report
contains no absolute path and no remote URL. Paths are relative to the
output directory, and messages are redacted like those of a provenance
report, with the output directory as ``<output>``.
"""

from __future__ import annotations

import platform
from collections.abc import Callable
from enum import StrEnum
from pathlib import Path
from typing import Any

from opentlv_workspace.full_integration import (
    SCENARIOS,
    SMOKE_DIRECTORY,
    FullResult,
    RepositoryCoverage,
    ScenarioResult,
    SmokeResult,
)
from opentlv_workspace.provenance import RunStatus, make_redactor
from opentlv_workspace.remotes import Transport

SCHEMA = "opentlv-full-integration"
SCHEMA_VERSION = 1

# The aggregated report, in the output directory.
REPORT_NAME = "full-integration.json"

# The run name of the Core smoke, as used in runs, actual, and durations_ms.
SMOKE_RUN = SMOKE_DIRECTORY

# The source of a problem that full integration found itself.
FULL_SOURCE = "full integration"

OUTPUT_PLACEHOLDER = "<output>"


class Scope(StrEnum):
    """What one run of full integration checks."""

    # The checkout of every pinned repository, without running anything.
    CHECKOUT_PROVENANCE = "checkout-provenance"
    # The Core build, installation, and examples at the pinned commit.
    CORE_RUNTIME = "core-runtime"


def build_full_report(
    result: FullResult, root: Path, output: Path, transport: Transport
) -> dict[str, Any]:
    """Return the aggregated report of ``result`` as JSON-compatible data.

    ``root`` is the host checkout, ``output`` the directory of the reports,
    and ``transport`` the transport of the remote scenario. Paths of
    reports are given relative to ``output``.
    """
    redact = make_redactor(
        root.resolve(), None, None, [(output.absolute(), OUTPUT_PLACEHOLDER)]
    )
    smoke = result.smoke
    return {
        "schema": SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "status": (RunStatus.PASSED if result.passed else RunStatus.FAILED).value,
        "workspace": {"revision": _workspace_revision(result)},
        "options": {
            "transport": transport.value,
            "core_smoke": None if smoke is None else smoke.scenario.value,
        },
        "platform": {
            "system": platform.system() or None,
            "machine": platform.machine() or None,
            "python": platform.python_version(),
        },
        "runs": [
            *(_scenario_run(item, output) for item in result.scenarios),
            _smoke_run(result, output),
        ],
        "repositories": [_repository_entry(item, result) for item in result.coverage],
        "durations_ms": {
            **{
                item.scenario.value: _milliseconds(item.duration)
                for item in result.scenarios
            },
            SMOKE_RUN: None if smoke is None else _milliseconds(smoke.duration),
            "total": _milliseconds(result.duration),
        },
        "problems": _problems(result, output, redact),
    }


def _workspace_revision(result: FullResult) -> str | None:
    """Return the workspace revision that all accepted evidence records.

    ``None`` if no accepted report records one, or if they disagree, which
    full integration reports as a problem.
    """
    reports = [item.report for item in _accepted(result)]
    revisions = {report["workspace"]["revision"] for report in reports}
    if len(revisions) != 1:
        return None
    return revisions.pop()


def _accepted(result: FullResult) -> list[ScenarioResult | SmokeResult]:
    runs: list[ScenarioResult | SmokeResult] = [
        item for item in result.scenarios if item.accepted
    ]
    if result.smoke is not None and result.smoke.accepted:
        runs.append(result.smoke)
    return runs


def _scenario_run(item: ScenarioResult, output: Path) -> dict[str, Any]:
    return {
        "name": item.scenario.value,
        "scope": Scope.CHECKOUT_PROVENANCE.value,
        "scenario": item.scenario.value,
        "outcome": item.outcome.value,
        "exit_status": item.returncode,
        "report": _report(item, output),
    }


def _smoke_run(result: FullResult, output: Path) -> dict[str, Any]:
    smoke = result.smoke
    return {
        "name": SMOKE_RUN,
        "scope": Scope.CORE_RUNTIME.value,
        "scenario": None if smoke is None else smoke.scenario.value,
        "outcome": result.smoke_outcome.value,
        "exit_status": None if smoke is None else smoke.returncode,
        "report": None if smoke is None else _report(smoke, output),
    }


def _report(item: ScenarioResult | SmokeResult, output: Path) -> str | None:
    """Return the path of the report that ``item`` wrote, relative to ``output``.

    ``None`` if the run did not start, so that a report of an earlier run is
    never named, or if it wrote no report. Only what was found when the
    report was read counts; the file system is not checked again.
    """
    if item.returncode is None or not item.report_written:
        return None
    return _relative(item.report_path, output)


def _repository_entry(item: RepositoryCoverage, result: FullResult) -> dict[str, Any]:
    actual: dict[str, str | None] = {scenario.value: None for scenario in SCENARIOS}
    for run in result.scenarios:
        if run.report is not None and run.accepted:
            actual[run.scenario.value] = _actual_revision(
                run.report["repositories"], item.directory
            )
    smoke = result.smoke
    repository = (
        None
        if smoke is None or not smoke.accepted or smoke.report is None
        else (smoke.report["repository"])
    )
    actual[SMOKE_RUN] = (
        None if repository is None else _actual_revision([repository], item.directory)
    )
    return {
        "directory": item.directory,
        "repository": item.repository,
        "revision": item.revision,
        "actual": actual,
        "verified_in": [scenario.value for scenario in item.verified],
        "contract": None if item.contract is None else item.contract.value,
        "coverage": item.classification.value,
    }


def _actual_revision(entries: list[dict[str, Any]], directory: str) -> str | None:
    for entry in entries:
        if entry["directory"] == directory:
            revision: str | None = entry["actual"]["revision"]
            return revision
    return None


def _problems(
    result: FullResult, output: Path, redact: Callable[[str], str]
) -> list[dict[str, Any]]:
    """Return every problem of the run, in the order of the runs.

    An accepted report contributes its own problems; a rejected one
    contributes why it was rejected, with its path as the location. The
    problems found across the runs follow. Every text is redacted again,
    so a path that a report left in place is never repeated.
    """
    problems: list[dict[str, Any]] = []
    runs: list[tuple[str, ScenarioResult | SmokeResult]] = [
        (item.scenario.value, item) for item in result.scenarios
    ]
    if result.smoke is not None:
        runs.append((SMOKE_RUN, result.smoke))
    for name, run in runs:
        if run.report is not None and run.accepted:
            problems.extend(
                _problem(
                    name, item["source"], item["location"], item["message"], redact
                )
                for item in run.report["problems"]
            )
        else:
            location = _relative(run.report_path, output)
            problems.extend(
                _problem(name, FULL_SOURCE, location, message, redact)
                for message in run.problems
            )
    problems.extend(
        _problem(None, FULL_SOURCE, None, message, redact)
        for message in result.problems
    )
    return problems


def _problem(
    run: str | None,
    source: str,
    location: str | None,
    message: str,
    redact: Callable[[str], str],
) -> dict[str, Any]:
    return {
        "run": run,
        "source": source,
        "location": None if location is None else redact(location),
        "message": redact(message),
    }


def _relative(path: Path, output: Path) -> str:
    """Return ``path`` relative to ``output`` with ``/`` as the separator."""
    return path.absolute().relative_to(output.absolute()).as_posix()


def _milliseconds(seconds: float | None) -> int | None:
    return None if seconds is None else round(seconds * 1000)
