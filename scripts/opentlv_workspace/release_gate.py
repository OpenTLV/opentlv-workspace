# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Gate a Workspace release candidate on its exact-SHA Full integration evidence.

The release gate is the read-only validation stage of the release workflow,
as described in the "Release gate" section of docs/ci.md. It accepts a
candidate only if one dispatch of that workflow on ``main`` ran Full
integration of exactly the candidate commit twice, with the Core smoke in
the remote and in the existing scenario, on every platform, and every
result agrees:

- the workflow run: its repository, workflow file, event, branch, and
  commit, as GitHub records them;
- its jobs: the candidate job and, for each Full integration run, every
  platform job and the aggregate ``full-integration`` job, each present
  once and completed with success at the candidate commit;
- its artifacts: exactly one unexpired artifact per run and platform, of
  this run and the candidate commit, and no other Full integration
  artifact;
- the downloaded reports: each provenance, Core smoke, and aggregated
  report of each artifact must follow its documented format, checked by
  the independent oracles of tests/support.py, and must pass the checks
  that full integration applies, for the candidate revision and pins, on
  the platform and with the smoke that the artifact stands for.

The aggregated reports of each run are then bound to the candidate with
the release snapshot of :mod:`opentlv_workspace.snapshot`, one snapshot per
run, so the snapshot contract is applied unchanged. Every problem is
collected, and the snapshots are returned only if there is none.

Nothing here contacts GitHub or changes a checkout: the run, its jobs, and
its artifacts are read from files that the workflow saved from the GitHub
API, and the reports from the downloaded artifacts.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from opentlv_workspace.diagnostics import Diagnostic
from opentlv_workspace.full_integration import (
    SCENARIOS,
    SMOKE_DIRECTORY,
    SMOKE_REPORT,
    Pins,
    read_pins,
    report_problems,
    smoke_problems,
)
from opentlv_workspace.full_report import REPORT_NAME
from opentlv_workspace.selection import Scenario
from opentlv_workspace.snapshot import SnapshotResult, generate_snapshot, read_evidence
from opentlv_workspace.submodules import HOST_IDENTITY

# The workflow run that may stand for a release candidate.
REPOSITORY = HOST_IDENTITY.split("/", 1)[1]
WORKFLOW_PATH = ".github/workflows/release.yml"
EVENT = "workflow_dispatch"
BRANCH = "main"

# The jobs of the release workflow and of each Full integration run.
CANDIDATE_JOB = "candidate"
AGGREGATE_JOB = "full-integration"

# Full integration runs once for each scenario of the Core smoke, in this
# order. Each run checks both checkout scenarios.
SMOKE_SCENARIOS = (Scenario.REMOTE, Scenario.EXISTING)

ARTIFACT_PREFIX = "full-integration-"

# Sources of diagnostics.
RUN_SOURCE = "run"
JOBS_SOURCE = "jobs"
ARTIFACTS_SOURCE = "artifacts"
EVIDENCE_SOURCE = "evidence"


@dataclass(frozen=True)
class Platform:
    """A platform of the Full integration workflow.

    ``image`` is the runner image, ``system`` and ``machine`` what Python's
    :mod:`platform` reports on it, and ``smoke`` whether the Core smoke
    runs there.
    """

    image: str
    system: str
    machine: str
    smoke: bool


# The matrix of .github/workflows/full-integration.yml.
PLATFORMS = (
    Platform("ubuntu-24.04", "Linux", "x86_64", smoke=True),
    Platform("windows-2022", "Windows", "AMD64", smoke=True),
    Platform("macos-15", "Darwin", "arm64", smoke=False),
)

Oracle = Callable[[object], list[str]]


@dataclass(frozen=True)
class Oracles:
    """Independent checks of the documented report formats.

    Each returns how a parsed report breaks its documented format; an
    empty list means it follows it. The gate uses those of tests/support.py,
    which do not share code with the scripts that write the reports.
    """

    provenance: Oracle
    smoke: Oracle
    full: Oracle


@dataclass(frozen=True)
class GateResult:
    """What checking a release candidate found.

    ``snapshots`` holds the snapshot of each Full integration run, by smoke
    scenario and in :data:`SMOKE_SCENARIOS` order, and is empty if a
    diagnostic was found. ``pins`` are the pins of the candidate, or
    ``None`` if they cannot be read.
    """

    snapshots: tuple[tuple[Scenario, dict[str, Any]], ...]
    pins: Pins | None
    diagnostics: tuple[Diagnostic, ...]


def caller_job(scenario: Scenario) -> str:
    """Return the release workflow job that runs Full integration for ``scenario``."""
    return f"full-{scenario.value}"


def platform_job(scenario: Scenario, platform: Platform) -> str:
    """Return the name that GitHub gives the job of ``platform`` in that run."""
    return f"{caller_job(scenario)} / full integration ({platform.image})"


def aggregate_job(scenario: Scenario) -> str:
    """Return the name that GitHub gives the aggregate job of that run."""
    return f"{caller_job(scenario)} / {AGGREGATE_JOB}"


def artifact_name(scenario: Scenario, platform: Platform) -> str:
    """Return the name of the reports artifact of ``platform`` in that run."""
    return f"{ARTIFACT_PREFIX}{scenario.value}-{platform.image}"


def snapshot_name(scenario: Scenario) -> str:
    """Return the file name of the snapshot of the run for ``scenario``."""
    return f"snapshot-{scenario.value}.json"


def required_jobs() -> tuple[str, ...]:
    """Return every job that must have succeeded, in workflow order."""
    names = [CANDIDATE_JOB]
    for scenario in SMOKE_SCENARIOS:
        names.extend(platform_job(scenario, platform) for platform in PLATFORMS)
        names.append(aggregate_job(scenario))
    return tuple(names)


def required_artifacts() -> tuple[str, ...]:
    """Return every artifact that must exist, in workflow order."""
    return tuple(
        artifact_name(scenario, platform)
        for scenario in SMOKE_SCENARIOS
        for platform in PLATFORMS
    )


def check_release_gate(
    root: Path,
    evidence: Path,
    *,
    run: Path,
    jobs: Path,
    artifacts: Path,
    revision: str,
    run_id: int,
    output: Path,
    oracles: Oracles,
    git: Path | None = None,
    search_path: str | None = None,
) -> GateResult:
    """Check the candidate checkout ``root`` and the evidence of its release run.

    ``run``, ``jobs``, and ``artifacts`` are the GitHub API responses for
    the workflow run ``run_id``, its latest jobs, and its artifacts.
    ``evidence`` holds one downloaded directory per artifact. ``revision``
    is the candidate commit, and ``output`` the directory where the caller
    will write the snapshots. ``git`` and ``search_path`` locate Git as in
    :func:`opentlv_workspace.git.discover_git`. Nothing is changed.
    """
    diagnostics: list[Diagnostic] = []
    for source, path, judge in (
        (RUN_SOURCE, run, run_problems),
        (JOBS_SOURCE, jobs, job_problems),
        (ARTIFACTS_SOURCE, artifacts, artifact_problems),
    ):
        item, problem = read_evidence(path)
        found = [str(problem)] if item is None else judge(item.report, run_id, revision)
        diagnostics.extend(Diagnostic(source, str(path), text) for text in found)

    # generate_snapshot() reports why the pins cannot be read.
    pins, _ = read_pins(root)
    diagnostics.extend(evidence_problems(evidence, pins, revision, oracles))

    results: list[tuple[Scenario, SnapshotResult]] = []
    for scenario in SMOKE_SCENARIOS:
        result = generate_snapshot(
            root,
            [
                evidence / artifact_name(scenario, platform) / REPORT_NAME
                for platform in PLATFORMS
            ],
            revision=revision,
            output=output / snapshot_name(scenario),
            git=git,
            search_path=search_path,
        )
        results.append((scenario, result))
        # Both snapshots check the same candidate checkout and pins, so
        # their problems are reported once.
        diagnostics.extend(
            item for item in result.diagnostics if item not in diagnostics
        )

    snapshots = tuple(
        (scenario, result.snapshot)
        for scenario, result in results
        if result.snapshot is not None
    )
    if diagnostics or len(snapshots) != len(results):
        snapshots = ()
    return GateResult(snapshots, pins, tuple(diagnostics))


def run_problems(run: dict[str, Any], run_id: int, revision: str) -> list[str]:
    """Return why ``run`` is not the release workflow run of ``revision``.

    ``run`` is the GitHub API object of the workflow run ``run_id``. It must
    be a run of the release workflow of this repository, dispatched on
    ``main`` at ``revision``.
    """
    problems = _field_problems(
        run,
        {
            "id": run_id,
            "path": WORKFLOW_PATH,
            "event": EVENT,
            "head_branch": BRANCH,
            "head_sha": revision,
        },
    )
    for key in ("repository", "head_repository"):
        value = run.get(key)
        name = value.get("full_name") if isinstance(value, dict) else None
        if name != REPOSITORY:
            problems.append(
                f"{key}.full_name is {_json(name)}, not {_json(REPOSITORY)}"
            )
    return problems


def job_problems(listing: dict[str, Any], run_id: int, revision: str) -> list[str]:
    """Return why the jobs in ``listing`` do not show a passed release candidate.

    ``listing`` is the GitHub API list of the latest jobs of the workflow
    run ``run_id``. It must be complete, and each of :func:`required_jobs`
    must appear in it exactly once, completed with success at ``revision``.
    Other jobs, such as the gate itself, are not judged.
    """
    jobs = _items(listing, "jobs")
    if jobs is None:
        return ["is not a GitHub list of workflow jobs"]
    problems = _complete(listing, jobs, "jobs")
    expected = {
        "run_id": run_id,
        "head_sha": revision,
        "status": "completed",
        "conclusion": "success",
    }
    for name in required_jobs():
        found = [job for job in jobs if job.get("name") == name]
        if len(found) != 1:
            problems.append(_count_problem("job", name, len(found)))
            continue
        problems.extend(
            f"job {name!r}: {text}" for text in _field_problems(found[0], expected)
        )
    return problems


def artifact_problems(listing: dict[str, Any], run_id: int, revision: str) -> list[str]:
    """Return why the artifacts in ``listing`` are not the evidence of the run.

    ``listing`` is the GitHub API list of the artifacts of the workflow run
    ``run_id``. It must be complete, and each of :func:`required_artifacts`
    must appear in it exactly once, unexpired, from that run at
    ``revision``. No other Full integration artifact may appear, so every
    report that the gate reads has one known origin.
    """
    artifacts = _items(listing, "artifacts")
    if artifacts is None:
        return ["is not a GitHub list of workflow artifacts"]
    problems = _complete(listing, artifacts, "artifacts")
    required = required_artifacts()
    for item in artifacts:
        name = item.get("name")
        if isinstance(name, str) and name.startswith(ARTIFACT_PREFIX):
            if name not in required:
                problems.append(
                    f"has the artifact {name!r}, which no Full integration run "
                    "of the release workflow uploads"
                )
    for name in required:
        found = [item for item in artifacts if item.get("name") == name]
        if len(found) != 1:
            problems.append(_count_problem("artifact", name, len(found)))
            continue
        artifact = found[0]
        problems.extend(
            f"artifact {name!r}: {text}"
            for text in _field_problems(artifact, {"expired": False})
        )
        origin = artifact.get("workflow_run")
        if not isinstance(origin, dict):
            origin = {}
        problems.extend(
            f"artifact {name!r}: workflow_run.{text}"
            for text in _field_problems(origin, {"id": run_id, "head_sha": revision})
        )
    return problems


def evidence_problems(
    directory: Path, pins: Pins | None, revision: str, oracles: Oracles
) -> list[Diagnostic]:
    """Return every problem of the downloaded artifacts in ``directory``.

    ``directory`` must hold exactly one directory per required artifact.
    Each report in them must follow its documented format according to
    ``oracles``. Unless ``pins`` is ``None``, which is reported elsewhere,
    each provenance and Core smoke report must also pass the checks of
    full integration for ``revision`` and ``pins``, and each report must
    stand for the platform and the smoke scenario of its artifact.
    """
    try:
        names = sorted(path.name for path in directory.iterdir())
    except OSError as error:
        reason = error.strerror or str(error)
        return [
            Diagnostic(EVIDENCE_SOURCE, str(directory), f"cannot be read: {reason}")
        ]
    required = required_artifacts()
    diagnostics = [
        Diagnostic(
            EVIDENCE_SOURCE,
            str(directory / name),
            "is not the download of a required artifact",
        )
        for name in names
        if name not in required
    ]
    for scenario in SMOKE_SCENARIOS:
        for platform in PLATFORMS:
            base = directory / artifact_name(scenario, platform)
            if not base.is_dir():
                diagnostics.append(
                    Diagnostic(EVIDENCE_SOURCE, str(base), "was not downloaded")
                )
                continue
            diagnostics.extend(
                _artifact_problems(base, scenario, platform, pins, revision, oracles)
            )
    return diagnostics


def _artifact_problems(
    base: Path,
    scenario: Scenario,
    platform: Platform,
    pins: Pins | None,
    revision: str,
    oracles: Oracles,
) -> list[Diagnostic]:
    """Return the problems of the reports of one downloaded artifact."""
    smoke = scenario if platform.smoke else None
    checks: list[tuple[str, Oracle, Callable[[dict[str, Any]], list[str]]]] = [
        (
            REPORT_NAME,
            oracles.full,
            lambda report: _full_problems(report, platform, smoke),
        ),
    ]
    for checked in SCENARIOS:
        checks.append(
            (
                f"{checked.value}.json",
                oracles.provenance,
                lambda report, checked=checked: _scenario_problems(
                    report, checked, pins, revision
                ),
            )
        )
    smoke_path = f"{SMOKE_DIRECTORY}/{SMOKE_REPORT}"
    diagnostics: list[Diagnostic] = []
    if smoke is not None:
        checks.append(
            (
                smoke_path,
                oracles.smoke,
                lambda report: _smoke_problems(report, smoke, platform, pins, revision),
            )
        )
    elif (base / SMOKE_DIRECTORY).exists():
        diagnostics.append(
            Diagnostic(
                str(base / SMOKE_DIRECTORY),
                None,
                f"holds Core smoke evidence, but the smoke does not run on "
                f"{platform.image}",
            )
        )
    for relative, oracle, judge in checks:
        path = base / relative
        item, problem = read_evidence(path)
        if item is None:
            found = [str(problem)]
        else:
            found = [
                f"does not follow the documented format: {text}"
                for text in oracle(item.report)
            ] or judge(item.report)
        diagnostics.extend(Diagnostic(str(path), None, text) for text in found)
    return diagnostics


def _full_problems(
    report: dict[str, Any], platform: Platform, smoke: Scenario | None
) -> list[str]:
    """Return why an aggregated report does not stand for its artifact.

    Everything else in it is judged by the snapshot.
    """
    problems = []
    found = (report["platform"]["system"], report["platform"]["machine"])
    if found != (platform.system, platform.machine):
        problems.append(
            f"records the platform {found[0]} {found[1]}, not {platform.system} "
            f"{platform.machine} of {platform.image}"
        )
    expected = None if smoke is None else smoke.value
    found_smoke = report["options"]["core_smoke"]
    if found_smoke != expected:
        problems.append(
            f"records the Core smoke scenario {_json(found_smoke)}, "
            f"not {_json(expected)}"
        )
    return problems


def _scenario_problems(
    report: dict[str, Any], scenario: Scenario, pins: Pins | None, revision: str
) -> list[str]:
    if pins is None:
        return []
    return [
        *report_problems(report, scenario, 0, pins),
        *_revision_problems(report, revision),
    ]


def _smoke_problems(
    report: dict[str, Any],
    scenario: Scenario,
    platform: Platform,
    pins: Pins | None,
    revision: str,
) -> list[str]:
    problems = []
    toolchain = report["toolchain"]
    found = (toolchain["system"], toolchain["machine"])
    if found != (platform.system, platform.machine):
        problems.append(
            f"ran on {found[0]} {found[1]}, not on {platform.system} "
            f"{platform.machine} of {platform.image}"
        )
    if pins is not None:
        problems.extend(smoke_problems(report, scenario, 0, pins))
        problems.extend(_revision_problems(report, revision))
    return problems


def _revision_problems(report: dict[str, Any], revision: str) -> list[str]:
    found = report["workspace"]["revision"]
    if found != revision:
        return [
            f"records the workspace revision {_json(found)}, not the candidate "
            f"{revision}"
        ]
    return []


def _items(listing: dict[str, Any], key: str) -> list[dict[str, Any]] | None:
    items = listing.get(key)
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        return None
    return items


def _complete(
    listing: dict[str, Any], items: Sequence[dict[str, Any]], key: str
) -> list[str]:
    """Return a problem if ``listing`` holds fewer ``items`` than it counts."""
    total = listing.get("total_count")
    if type(total) is not int or total != len(items):
        return [
            f"lists {len(items)} {key} of a total_count of {_json(total)}; an "
            "incomplete list cannot show that nothing is missing"
        ]
    return []


def _field_problems(item: dict[str, Any], expected: dict[str, Any]) -> list[str]:
    """Return each field of ``item`` that differs from ``expected``.

    The JSON types must match, so ``true`` is never ``1``.
    """
    problems = []
    for key, value in expected.items():
        found = item.get(key)
        if type(found) is not type(value) or found != value:
            problems.append(f"{key} is {_json(found)}, not {_json(value)}")
    return problems


def _count_problem(kind: str, name: str, count: int) -> str:
    if count == 0:
        return f"has no {kind} {name!r}"
    return f"has {count} {kind}s named {name!r}; it is ambiguous which one counts"


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False)
