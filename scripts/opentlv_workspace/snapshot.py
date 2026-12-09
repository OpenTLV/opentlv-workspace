# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Generate and verify the release snapshot of a Workspace candidate.

A release snapshot binds one Workspace candidate commit to the reviewed
pins of its ``integration.toml`` and to the passed Full integration
evidence of that commit, as defined in the "Release snapshot" section of
docs/integration.md. It records:

- the candidate: the host repository and the commit at ``HEAD`` of a clean
  candidate checkout;
- one entry per pin, in inventory order, as the candidate's inventory and
  manifest define it;
- one entry per aggregated Full integration report, with the SHA-256
  digest of its bytes, its platform and options, the outcome of each run,
  and the coverage of each pinned repository.

Nothing here repeats an existing check: the candidate checkout is checked
as a provenance report checks the host checkout, and the pins are read
with the validation that full integration uses. Only the aggregated
report, which nothing else reads, is checked here. Evidence is accepted
only if it says passed for exactly the candidate revision and pins.

The snapshot is deterministic. It contains no time stamp, path, duration,
or host name, so the same candidate commit and the same evidence files
give the same bytes, wherever the checkout is and in whatever order the
evidence is given. No checkout is changed: the snapshot is never written
over the evidence or into the candidate checkout, except at a path that
Git ignores.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from opentlv_workspace.bootstrap import HOST_SOURCE
from opentlv_workspace.coverage import RuntimeContract, runtime_contract
from opentlv_workspace.diagnostics import Diagnostic
from opentlv_workspace.full_integration import (
    SCENARIOS,
    SMOKE_DIRECTORY,
    SMOKE_REPORT,
    CoverageClass,
    Pins,
    ScenarioOutcome,
    SmokeOutcome,
    read_pins,
)
from opentlv_workspace.full_report import SCHEMA as FULL_SCHEMA
from opentlv_workspace.full_report import SCHEMA_VERSION as FULL_SCHEMA_VERSION
from opentlv_workspace.full_report import SMOKE_RUN, Scope
from opentlv_workspace.git import GitError, discover_git, query_git
from opentlv_workspace.inventory import HOST_IDENTITY
from opentlv_workspace.provenance import RunStatus, inspect_workspace, render_report
from opentlv_workspace.remotes import Transport
from opentlv_workspace.selection import Scenario

SCHEMA = "opentlv-workspace-release-snapshot"
SCHEMA_VERSION = 1

# The default snapshot, relative to the host checkout.
SNAPSHOT_PATH = Path("build") / "release" / "snapshot.json"

# Sources of diagnostics.
PINS_SOURCE = "pins"
EVIDENCE_SOURCE = "evidence"
OUTPUT_SOURCE = "output"
GIT_SOURCE = "git"

# The keys of an aggregated report, in their documented order.
_FULL_KEYS = (
    "schema",
    "schema_version",
    "status",
    "workspace",
    "options",
    "platform",
    "runs",
    "repositories",
    "durations_ms",
    "problems",
)
_PLATFORM_KEYS = ("system", "machine", "python")
_RUN_NAMES = (*(scenario.value for scenario in SCENARIOS), SMOKE_RUN)


@dataclass(frozen=True)
class EvidenceFile:
    """An aggregated Full integration report as it was read.

    ``digest`` is the SHA-256 digest of the bytes that were parsed into
    ``report``, so the snapshot names exactly the evidence that was judged.
    """

    path: Path
    digest: str
    report: dict[str, Any]


@dataclass(frozen=True)
class SnapshotResult:
    """What generating a snapshot found.

    ``snapshot`` is the snapshot, or ``None`` if a diagnostic was found.
    ``revision`` is the commit at ``HEAD`` of the candidate checkout and
    ``pins`` its pins, each ``None`` if it was not read. ``evidence`` holds
    the evidence that was read and accepted, in snapshot order.
    """

    snapshot: dict[str, Any] | None
    revision: str | None
    pins: Pins | None
    evidence: tuple[EvidenceFile, ...]
    diagnostics: tuple[Diagnostic, ...]


def generate_snapshot(
    root: Path,
    evidence: Sequence[Path],
    *,
    revision: str | None = None,
    output: Path | None = None,
    git: Path | None = None,
    search_path: str | None = None,
) -> SnapshotResult:
    """Return the snapshot of the candidate checkout ``root`` and its evidence.

    The checkout must be the clean root of a Git work tree, as for a
    provenance report, and its ``HEAD`` must be ``revision`` if it is
    given. Its inventory and manifest must be valid. Each path of
    ``evidence`` must be a passed aggregated Full integration report of
    exactly that revision and those pins, and no two may come from the
    same file or platform. ``output``, where the caller will write the
    snapshot, must pass :func:`output_problem`. Every problem is collected;
    the snapshot is returned only if there is none. ``git`` and
    ``search_path`` locate Git as in
    :func:`opentlv_workspace.git.discover_git`. Nothing is changed.
    """
    host = root.resolve()
    diagnostics: list[Diagnostic] = []
    head: str | None = None
    try:
        found = discover_git(git, search_path=search_path)
    except GitError as error:
        diagnostics.append(Diagnostic(GIT_SOURCE, None, str(error)))
    else:
        workspace = inspect_workspace(host, found.executable)
        if workspace.problem is not None:
            diagnostics.append(Diagnostic(HOST_SOURCE, str(host), workspace.problem))
        else:
            head = workspace.revision
        if output is not None:
            problem = output_problem(host, output, found.executable, evidence)
            if problem is not None:
                diagnostics.append(Diagnostic(OUTPUT_SOURCE, str(output), problem))
    candidate = head
    if head is not None and revision is not None and head != revision:
        diagnostics.append(
            Diagnostic(
                HOST_SOURCE,
                str(host),
                f"is at {head}, not at the candidate revision {revision}; check "
                "out the candidate commit",
            )
        )
        candidate = None

    pins, problems = read_pins(host)
    diagnostics.extend(Diagnostic(PINS_SOURCE, None, item) for item in problems)

    accepted: list[EvidenceFile] = []
    if not evidence:
        diagnostics.append(
            Diagnostic(
                EVIDENCE_SOURCE,
                None,
                "no Full integration report was given; a snapshot needs at least one",
            )
        )
    for path in evidence:
        item, problem = read_evidence(path)
        if item is None:
            diagnostics.append(Diagnostic(str(path), None, str(problem)))
            continue
        if candidate is None or pins is None:
            # Without the candidate there is nothing to compare it with;
            # the reason is already reported.
            continue
        found_problems = evidence_problems(item.report, pins, candidate)
        diagnostics.extend(Diagnostic(str(path), None, text) for text in found_problems)
        if not found_problems:
            accepted.append(item)
    diagnostics.extend(_ambiguity(accepted))

    snapshot = None
    if not diagnostics and candidate is not None and pins is not None:
        snapshot = build_snapshot(candidate, pins, accepted)
    return SnapshotResult(
        snapshot, head, pins, tuple(_ordered(accepted)), tuple(diagnostics)
    )


def verify_snapshot(
    path: Path,
    root: Path,
    evidence: Sequence[Path],
    *,
    revision: str | None = None,
    git: Path | None = None,
    search_path: str | None = None,
) -> tuple[SnapshotResult, tuple[Diagnostic, ...]]:
    """Check the snapshot at ``path`` against the candidate and its evidence.

    The snapshot that :func:`generate_snapshot` returns for ``root`` and
    ``evidence`` is the expectation: the snapshot at ``path`` must be
    exactly its rendering, byte for byte. Return that result and every
    problem with the snapshot at ``path``; the snapshot is verified only if
    both carry no diagnostic. Nothing is changed.
    """
    result = generate_snapshot(
        root, evidence, revision=revision, git=git, search_path=search_path
    )
    source = str(path)
    try:
        data = path.read_bytes()
    except OSError as error:
        reason = error.strerror or str(error)
        return result, (Diagnostic(source, None, f"cannot be read: {reason}"),)
    found, problem = _load_json(data)
    if problem is not None:
        return result, (Diagnostic(source, None, problem),)
    if (
        not isinstance(found, dict)
        or found.get("schema") != SCHEMA
        or not _is_version(found.get("schema_version"), SCHEMA_VERSION)
    ):
        return result, (
            Diagnostic(
                source, None, f"is not an {SCHEMA} snapshot of version {SCHEMA_VERSION}"
            ),
        )
    expected = result.snapshot
    if expected is None:
        # The candidate or its evidence is not valid, as the result says.
        return result, ()
    problems = differences(found, expected)
    if not problems and data != render_report(expected).encode("utf-8"):
        problems = [
            "is not in the canonical form that generate writes, with two-space "
            "indentation, UTF-8, and LF line endings; regenerate it"
        ]
    return result, tuple(Diagnostic(source, None, item) for item in problems)


def output_problem(
    host: Path, output: Path, git: Path, evidence: Sequence[Path]
) -> str | None:
    """Describe why the snapshot must not be written to ``output``, or ``None``.

    Writing it must change neither the candidate checkout ``host`` nor the
    evidence. ``output`` is compared after links are resolved, and it may be
    inside ``host`` only at a path that Git ignores: a tracked file, a file
    that Git would see as untracked, and the Git directory are never
    ignored. ``git`` is the Git executable, and only reads.
    """
    target = output.resolve()
    for path in evidence:
        if path.resolve() == target:
            return f"is the evidence {path}; write the snapshot to another file"
    try:
        relative = target.relative_to(host)
    except ValueError:
        return None
    if relative.parts:
        try:
            result = query_git(
                git, host, "check-ignore", "--quiet", "--", relative.as_posix()
            )
        except GitError as error:
            return f"cannot be checked with Git: {error}"
        if result.returncode == 0:
            return None
    return (
        "is in the candidate checkout at a path that Git does not ignore, so "
        "writing the snapshot would change the checkout; write it under an "
        "ignored directory such as build/, or outside the checkout"
    )


def read_evidence(path: Path) -> tuple[EvidenceFile | None, str | None]:
    """Return the aggregated report at ``path`` with its digest, or why not.

    The file is read once, so the digest names exactly the bytes that were
    parsed.
    """
    try:
        data = path.read_bytes()
    except OSError as error:
        return None, f"cannot be read: {error.strerror or error}"
    report, problem = _load_json(data)
    if problem is not None:
        return None, problem
    if not isinstance(report, dict):
        return None, "is not a JSON object"
    return EvidenceFile(path, hashlib.sha256(data).hexdigest(), report), None


def evidence_problems(report: dict[str, Any], pins: Pins, revision: str) -> list[str]:
    """Return why ``report`` is not release evidence of ``revision`` and ``pins``.

    ``report`` must be an aggregated Full integration report of the
    documented version that says passed, records ``revision`` as the
    workspace revision, shows both scenarios and a requested Core smoke as
    passed, and lists exactly ``pins``, in order, each verified at its pin
    in both scenarios with the coverage that its runtime contract gives.
    Only the platform and the durations may take any well-formed value.
    An empty list means the report can be used.
    """
    if report.get("schema") != FULL_SCHEMA or not _is_version(
        report.get("schema_version"), FULL_SCHEMA_VERSION
    ):
        return [f"is not an {FULL_SCHEMA} report of version {FULL_SCHEMA_VERSION}"]
    if tuple(report) != _FULL_KEYS:
        return [f"has the keys {list(report)}, not {list(_FULL_KEYS)}"]

    problems: list[str] = []
    if report["status"] != RunStatus.PASSED:
        problems.append(
            f"says {report['status']!r}, not 'passed'; only a passed Full "
            "integration run is release evidence"
        )
    options = report["options"]
    smoke = options.get("core_smoke") if isinstance(options, dict) else None
    if smoke not in (None, *(scenario.value for scenario in Scenario)):
        smoke = None
    platform = report["platform"]
    if not (
        isinstance(platform, dict)
        and tuple(platform) == _PLATFORM_KEYS
        and all(_is_optional_text(platform[key]) for key in ("system", "machine"))
        and _is_text(platform["python"])
    ):
        problems.append(
            "platform must be an object with system and machine, each a "
            "string or null, and python, a string"
        )
    durations = report["durations_ms"]
    if not (
        isinstance(durations, dict)
        and tuple(durations) == (*_RUN_NAMES, "total")
        and all(_is_duration(value) for value in durations.values())
        and durations["total"] is not None
    ):
        problems.append(
            f"durations_ms must be an object with {', '.join(_RUN_NAMES)}, "
            "and total, each a whole number of milliseconds or null, and total "
            "not null"
        )
    if not problems:
        expected = _expected_report(revision, pins, report, smoke)
        problems.extend(differences(report, expected))
    return problems


def build_snapshot(
    revision: str, pins: Pins, evidence: Sequence[EvidenceFile]
) -> dict[str, Any]:
    """Return the snapshot of ``revision``, ``pins``, and accepted ``evidence``.

    The evidence is ordered by platform and digest, so the order in which
    it was given does not matter.
    """
    return {
        "schema": SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "workspace": {"repository": HOST_IDENTITY, "revision": revision},
        "repositories": [
            {"directory": directory, "repository": identity, "revision": pinned}
            for directory, identity, pinned in pins
        ],
        "evidence": [_evidence_entry(item) for item in _ordered(evidence)],
    }


def render_snapshot(snapshot: dict[str, Any]) -> str:
    """Return ``snapshot`` as the canonical text that generate writes."""
    return render_report(snapshot)


def differences(found: object, expected: object, label: str = "") -> list[str]:
    """Return how the JSON value ``found`` differs from ``expected``.

    Objects must have the same keys in the same order, and arrays the same
    length. Scalars must have the same JSON type and value, so ``true`` is
    never ``1``. Each difference is named by its path, such as
    ``repositories[1].revision``.
    """
    name = label or "the document"
    if isinstance(expected, dict):
        if not isinstance(found, dict):
            return [f"{name} is {_json(found)}, not an object"]
        if list(found) != list(expected):
            return [f"{name} has the keys {list(found)}, not {list(expected)}"]
        problems: list[str] = []
        for key, value in expected.items():
            path = f"{label}.{key}" if label else key
            problems.extend(differences(found[key], value, path))
        return problems
    if isinstance(expected, list):
        if not isinstance(found, list):
            return [f"{name} is {_json(found)}, not an array"]
        if len(found) != len(expected):
            return [f"{name} has {len(found)} entries, not {len(expected)}"]
        problems = []
        for index, (item, value) in enumerate(zip(found, expected, strict=True)):
            problems.extend(differences(item, value, f"{label}[{index}]"))
        return problems
    if type(found) is not type(expected) or found != expected:
        return [f"{name} is {_json(found)}, not {_json(expected)}"]
    return []


def _expected_report(
    revision: str, pins: Pins, report: dict[str, Any], smoke: str | None
) -> dict[str, Any]:
    """Return the passed aggregated report of ``revision`` and ``pins``.

    Its platform and durations are those of ``report``, and its smoke
    options are those that ``report`` records, if they are valid.
    """
    smoke_run: dict[str, Any] = {
        "name": SMOKE_RUN,
        "scope": Scope.CORE_RUNTIME.value,
        "scenario": smoke,
        "outcome": (
            SmokeOutcome.NOT_REQUESTED if smoke is None else SmokeOutcome.PASSED
        ).value,
        "exit_status": None if smoke is None else 0,
        "report": None if smoke is None else f"{SMOKE_DIRECTORY}/{SMOKE_REPORT}",
    }
    transport = (
        report["options"].get("transport")
        if isinstance(report["options"], dict)
        else None
    )
    if transport not in (item.value for item in Transport):
        # Any documented transport is accepted; another value is reported.
        transport = Transport.HTTPS.value
    return {
        "schema": FULL_SCHEMA,
        "schema_version": FULL_SCHEMA_VERSION,
        "status": RunStatus.PASSED.value,
        "workspace": {"revision": revision},
        "options": {"transport": transport, "core_smoke": smoke},
        "platform": report["platform"],
        "runs": [
            *(
                {
                    "name": scenario.value,
                    "scope": Scope.CHECKOUT_PROVENANCE.value,
                    "scenario": scenario.value,
                    "outcome": ScenarioOutcome.PASSED.value,
                    "exit_status": 0,
                    "report": f"{scenario.value}.json",
                }
                for scenario in SCENARIOS
            ),
            smoke_run,
        ],
        "repositories": [
            _expected_repository(directory, identity, pinned, smoke)
            for directory, identity, pinned in pins
        ],
        "durations_ms": report["durations_ms"],
        "problems": [],
    }


def _expected_repository(
    directory: str, identity: str, revision: str, smoke: str | None
) -> dict[str, Any]:
    contract = runtime_contract(identity)
    runtime = contract is RuntimeContract.CORE_SMOKE and smoke is not None
    return {
        "directory": directory,
        "repository": identity,
        "revision": revision,
        "actual": {
            **{scenario.value: revision for scenario in SCENARIOS},
            SMOKE_RUN: revision if runtime else None,
        },
        "verified_in": [scenario.value for scenario in SCENARIOS],
        # An unclassified repository fails full integration, so a passed
        # report never records null here.
        "contract": None if contract is None else contract.value,
        "coverage": (
            CoverageClass.RUNTIME if runtime else CoverageClass.CHECKOUT_ONLY
        ).value,
    }


def _evidence_entry(item: EvidenceFile) -> dict[str, Any]:
    report = item.report
    return {
        "sha256": item.digest,
        "schema": report["schema"],
        "schema_version": report["schema_version"],
        "status": report["status"],
        "platform": report["platform"],
        "options": report["options"],
        "runs": {run["name"]: run["outcome"] for run in report["runs"]},
        "coverage": {
            entry["directory"]: entry["coverage"] for entry in report["repositories"]
        },
    }


def _platform_key(item: EvidenceFile) -> tuple[str, str]:
    platform = item.report["platform"]
    return (platform["system"] or "", platform["machine"] or "")


def _ordered(evidence: Sequence[EvidenceFile]) -> list[EvidenceFile]:
    return sorted(evidence, key=lambda item: (*_platform_key(item), item.digest))


def _ambiguity(evidence: Sequence[EvidenceFile]) -> list[Diagnostic]:
    """Return a problem for each report that repeats a file or a platform.

    Two reports of one platform would make it ambiguous which run the
    snapshot stands for.
    """
    problems: list[Diagnostic] = []
    digests: dict[str, Path] = {}
    platforms: dict[tuple[str, str], Path] = {}
    for item in evidence:
        if item.digest in digests:
            problems.append(
                Diagnostic(
                    str(item.path),
                    None,
                    f"has the same content as {digests[item.digest]}; give each "
                    "report once",
                )
            )
            continue
        digests[item.digest] = item.path
        key = _platform_key(item)
        if key in platforms:
            system, machine = (part or "unknown" for part in key)
            problems.append(
                Diagnostic(
                    str(item.path),
                    None,
                    f"records the same platform ({system}, {machine}) as "
                    f"{platforms[key]}; give one report per platform",
                )
            )
            continue
        platforms[key] = item.path
    return problems


def _load_json(data: bytes) -> tuple[Any, str | None]:
    """Return the JSON value of ``data``, or ``None`` and why it is invalid.

    An object with a repeated key or a NaN or infinite number is invalid,
    because it could be read in more than one way.
    """

    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise _AmbiguousJson(f"repeats the key {key!r}")
            result[key] = value
        return result

    def constant(name: str) -> Any:
        raise _AmbiguousJson(f"contains {name}, which is not a JSON number")

    try:
        text = data.decode("utf-8")
        return json.loads(text, object_pairs_hook=unique, parse_constant=constant), None
    except _AmbiguousJson as error:
        return None, f"is not valid JSON: it {error}"
    except ValueError:
        return None, "is not UTF-8 encoded JSON"


class _AmbiguousJson(ValueError):
    """Raised for JSON text that could be read in more than one way."""


def _is_version(value: object, version: int) -> bool:
    # bool is a subclass of int, and true must not pass for version 1.
    return type(value) is int and value == version


def _is_text(value: object) -> bool:
    return isinstance(value, str) and bool(value)


def _is_optional_text(value: object) -> bool:
    return value is None or _is_text(value)


def _is_duration(value: object) -> bool:
    return value is None or (type(value) is int and value >= 0)


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False)
