# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Run the minimal Core integration smoke at the pinned Core revision.

The smoke builds and installs the Core library from the verified checkout
of the pinned commit, builds the Core examples against the installed
package, and runs them, with the commands that the Core README documents
at that commit. The contract is defined in the "Core smoke" section of
docs/integration.md:

1. The integration plan is resolved and the host checkout is checked, as
   for a provenance report, so that the workspace revision identifies the
   run.
2. CMake and CTest are located and must be recent enough for the Core
   build. If they are not, the smoke is unavailable: no runtime coverage
   was obtained, which is never reported as passed.
3. The Core checkout is selected and verified in the chosen scenario with
   :mod:`opentlv_workspace.selection`.
4. The steps in :class:`Step` run in order in a new temporary directory,
   each within a time limit, and stop at the first failure. The output of
   each step is kept in a log file.
5. The Core checkout is verified again, so that a step that changed the
   source fails the smoke.

The Core checkout is only read: every build directory and the
installation prefix are in the temporary directory, which is removed
before :func:`collect_smoke` returns. The report is deterministic for the
same checkouts and toolchain, and contains no absolute path.
"""

from __future__ import annotations

import json
import os
import platform
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path
from typing import Any

from opentlv_workspace.bootstrap import HOST_SOURCE, Target
from opentlv_workspace.diagnostics import Diagnostic
from opentlv_workspace.git import Git, GitError, discover_git, search_executable
from opentlv_workspace.provenance import (
    WORKSPACE_CHECKS,
    EvidenceStatus,
    WorkspaceEvidence,
    inspect_workspace,
    make_redactor,
    repository_entry,
)
from opentlv_workspace.remotes import DEFAULT_TRANSPORT, Transport
from opentlv_workspace.selection import (
    TEMPORARY_SOURCE,
    Component,
    IntegrationError,
    IntegrationPlan,
    Scenario,
    SelectedCheckout,
    plan_integration,
    remote_checkouts,
    remove_tree,
    select_siblings,
)
from opentlv_workspace.verification import Outcome, verify

SCHEMA = "opentlv-core-smoke"
SCHEMA_VERSION = 1

# The repository whose pinned commit the smoke builds.
CORE_IDENTITY = "github.com/OpenTLV/opentlv"

# The oldest CMake that builds, installs, and consumes the Core package.
MINIMUM_CMAKE = (3, 15)
CMAKE_SOURCE = "cmake"
SMOKE_SOURCE = "core smoke"

# The build configuration of every step.
CONFIGURATION = "Release"

TEMPORARY_PREFIX = "opentlv-core-smoke-"
SMOKE_PLACEHOLDER = "<smoke>"
LOG_DIRECTORY = "logs"

VERSION_TIMEOUT_SECONDS = 30
PROGRAM_TIMEOUT_SECONDS = 60

INSTALL_HINT = (
    "install CMake 3.15 or newer with a C99 and a C++17 compiler and add it "
    "to PATH, or pass its location with --cmake"
)

# The tests of the Core examples and the output that the Core README
# documents for each of them.
EXPECTED_OUTPUT = {
    "opentlv-write": "12 34 00 03 AA BB CC",
    "opentlv-read": "tag 12 34, value AA BB CC",
    "opentlv-write-cpp": "12 34 00 03 AA BB CC",
}

# Variables that would make CMake install into another directory or use
# another OpenTLV package than the one the smoke installed. They are
# removed from the environment of every step. Names are compared in
# upper case.
_PACKAGE_ENVIRONMENT = frozenset({"DESTDIR", "OPENTLV_DIR", "OPENTLV_ROOT"})

_CMAKE_VERSION = re.compile(r"cmake version (\d+)\.(\d+)(?:\.(\d+))?\S*")
_COMPILER = re.compile(
    r"^-- The (C|CXX) compiler identification is (.+?)\s*$", re.MULTILINE
)
_PACKAGE_DIRECTORY = re.compile(r"^OpenTLV_DIR:[A-Z]+=(.*?)\s*$", re.MULTILINE)


class SmokeStatus(StrEnum):
    """The result of a whole smoke run."""

    PASSED = "passed"
    FAILED = "failed"
    UNAVAILABLE = "unavailable"


class Step(StrEnum):
    """A step of the smoke, in the order the steps run."""

    CONFIGURE = "configure"
    BUILD = "build"
    INSTALL = "install"
    EXAMPLES_CONFIGURE = "examples-configure"
    EXAMPLES_BUILD = "examples-build"
    EXAMPLES_TEST = "examples-test"
    EXAMPLES_OUTPUT = "examples-output"


# The time limit of each step, in seconds.
TIMEOUTS = {
    Step.CONFIGURE: 600,
    Step.BUILD: 1800,
    Step.INSTALL: 300,
    Step.EXAMPLES_CONFIGURE: 600,
    Step.EXAMPLES_BUILD: 1800,
    Step.EXAMPLES_TEST: 300,
    Step.EXAMPLES_OUTPUT: 60,
}


@dataclass(frozen=True)
class Toolchain:
    """CMake and CTest, as the command prefixes that run them."""

    cmake: tuple[str, ...]
    ctest: tuple[str, ...]
    version: str


class ToolchainError(Exception):
    """Raised when CMake or CTest cannot be found or is not recent enough."""


@dataclass(frozen=True)
class Layout:
    """Where the smoke reads its source and writes its build output.

    ``source`` is the Core checkout, which is only read. Everything else is
    inside ``work``, the temporary directory of the smoke.
    """

    source: Path
    work: Path

    @property
    def build(self) -> Path:
        return self.work / "build"

    @property
    def install(self) -> Path:
        return self.work / "install"

    @property
    def examples(self) -> Path:
        return self.work / "build-examples"


@dataclass(frozen=True)
class Command:
    """A step, the program that it runs, its arguments, and its directory."""

    step: Step
    program: str
    args: tuple[str, ...]
    directory: Path


@dataclass(frozen=True)
class StepResult:
    """What one step did.

    ``returncode`` is ``None`` if the step did not run, could not be
    started, or exceeded its time limit. ``problem`` explains a failure.
    """

    step: Step
    args: tuple[str, ...]
    program: str
    outcome: Outcome
    returncode: int | None = None
    problem: str | None = None


@dataclass(frozen=True)
class SmokeEvidence:
    """Everything that one smoke run found.

    ``component`` is the pinned Core repository, or ``None`` if the plan
    could not be resolved or pins no Core repository. ``checkout`` is its
    selected checkout and ``directory`` the directory of the checkouts.
    ``unavailable`` explains why the toolchain cannot run the smoke.
    ``unchanged`` tells whether the checkout passed verification again after
    the steps, or is ``None`` if no step ran. ``compilers`` maps ``C`` and
    ``CXX`` to the compiler identification that CMake reported.
    ``diagnostics`` lists every problem in the order it was found, including
    ``unavailable``.
    """

    scenario: Scenario
    host: Path
    git: Git | None
    workspace: WorkspaceEvidence
    component: Component | None
    checkout: SelectedCheckout | None
    directory: Path | None
    toolchain: Toolchain | None
    unavailable: Diagnostic | None
    steps: tuple[StepResult, ...]
    compilers: dict[str, str]
    unchanged: bool | None
    diagnostics: tuple[Diagnostic, ...]
    work: Path | None = None
    temporary: Path | None = None

    @property
    def status(self) -> SmokeStatus:
        """Passed, failed, or unavailable for lack of a toolchain."""
        checkout_verified = (
            self.checkout is not None
            and self.checkout.problem is None
            and self.checkout.verification is not None
            and self.checkout.verification.verified
        )
        failures = [item for item in self.diagnostics if item != self.unavailable]
        evidence_ok = (
            not failures
            and self.workspace.status is EvidenceStatus.VERIFIED
            and checkout_verified
        )
        if self.unavailable is not None and evidence_ok:
            return SmokeStatus.UNAVAILABLE
        if (
            evidence_ok
            and self.unavailable is None
            and self.unchanged is True
            and len(self.steps) == len(Step)
            and all(result.outcome is Outcome.PASSED for result in self.steps)
        ):
            return SmokeStatus.PASSED
        return SmokeStatus.FAILED


def find_cmake(explicit: Path | None = None, *, search_path: str | None = None) -> Path:
    """Return the absolute path of CMake, or raise :class:`ToolchainError`.

    ``explicit`` is a path given by the user. Without it, the absolute
    directories of ``search_path``, by default ``PATH``, are searched for
    ``cmake``, or ``cmake.exe`` on Windows.
    """
    if explicit is not None:
        path = Path(os.path.abspath(explicit))
        if not path.is_file():
            raise ToolchainError(f"--cmake {path} is not a file; {INSTALL_HINT}")
        return path
    name = "cmake.exe" if sys.platform == "win32" else "cmake"
    found = search_executable(name, search_path)
    if found is None:
        raise ToolchainError(
            f"{name} not found in the absolute PATH directories; {INSTALL_HINT}"
        )
    return found


def discover_toolchain(
    explicit: Path | None = None, *, search_path: str | None = None
) -> Toolchain:
    """Find CMake and the CTest next to it, and check the CMake version.

    CTest must be in the directory of CMake, with the same file extension,
    so that both come from the same installation. :class:`ToolchainError`
    is raised if either is missing, if CMake does not run, or if it is older
    than :data:`MINIMUM_CMAKE`.
    """
    cmake = find_cmake(explicit, search_path=search_path)
    ctest = cmake.with_name("ctest" + cmake.suffix)
    if not ctest.is_file():
        raise ToolchainError(
            f"{ctest} not found next to {cmake}; CTest must come from the same "
            f"CMake installation"
        )
    version = cmake_version((str(cmake),))
    return Toolchain((str(cmake),), (str(ctest),), version)


def cmake_version(cmake: Sequence[str]) -> str:
    """Run ``cmake --version`` and return the version if it is recent enough."""
    try:
        completed = subprocess.run(
            [*cmake, "--version"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=VERSION_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise ToolchainError(
            f"cmake --version did not finish within {VERSION_TIMEOUT_SECONDS} seconds"
        ) from None
    except OSError as error:
        raise ToolchainError(
            f"cannot run {cmake[-1]}: {error.strerror or error}"
        ) from None
    lines = completed.stdout.strip().splitlines()
    match = _CMAKE_VERSION.fullmatch(lines[0].strip()) if lines else None
    if completed.returncode != 0 or match is None:
        raise ToolchainError(
            f"cmake --version failed with exit status {completed.returncode} or "
            f"printed no version; {INSTALL_HINT}"
        )
    version = match.group(0).removeprefix("cmake version ")
    found = (int(match.group(1)), int(match.group(2)))
    if found < MINIMUM_CMAKE:
        minimum = ".".join(str(part) for part in MINIMUM_CMAKE)
        raise ToolchainError(
            f"CMake {version} is older than {minimum}, which the Core build "
            f"requires; {INSTALL_HINT}"
        )
    return version


def smoke_commands(layout: Layout) -> tuple[Command, ...]:
    """Return the command of every step, in the order of :class:`Step`.

    The commands are those of the "Build and install" and "Run the
    examples" sections of the Core README, with the build directories and
    the installation prefix in ``layout.work``. The last step lists the
    example tests, so that each can be run and its output compared.
    """
    source, build, install = str(layout.source), str(layout.build), str(layout.install)
    examples = str(layout.examples)
    configuration = f"-DCMAKE_BUILD_TYPE={CONFIGURATION}"
    return (
        Command(
            Step.CONFIGURE,
            "cmake",
            ("-S", source, "-B", build, configuration),
            layout.work,
        ),
        Command(
            Step.BUILD,
            "cmake",
            ("--build", build, "--config", CONFIGURATION),
            layout.work,
        ),
        Command(
            Step.INSTALL,
            "cmake",
            ("--install", build, "--config", CONFIGURATION, "--prefix", install),
            layout.work,
        ),
        Command(
            Step.EXAMPLES_CONFIGURE,
            "cmake",
            (
                "-S",
                str(layout.source / "examples"),
                "-B",
                examples,
                configuration,
                f"-DCMAKE_PREFIX_PATH={install}",
            ),
            layout.work,
        ),
        Command(
            Step.EXAMPLES_BUILD,
            "cmake",
            ("--build", examples, "--config", CONFIGURATION),
            layout.work,
        ),
        Command(
            Step.EXAMPLES_TEST,
            "ctest",
            ("-C", CONFIGURATION, "-V"),
            layout.examples,
        ),
        Command(
            Step.EXAMPLES_OUTPUT,
            "ctest",
            ("-C", CONFIGURATION, "--show-only=json-v1"),
            layout.examples,
        ),
    )


def smoke_environment() -> dict[str, str]:
    """Return the environment of every step.

    The variables in :data:`_PACKAGE_ENVIRONMENT` are removed, and MSBuild
    node reuse is turned off, so that no build process outlives its step
    and keeps files open in the temporary directory.
    """
    environment = {
        key: value
        for key, value in os.environ.items()
        if key.upper() not in _PACKAGE_ENVIRONMENT
    }
    environment["MSBUILDDISABLENODEREUSE"] = "1"
    return environment


def run_steps(
    toolchain: Toolchain,
    layout: Layout,
    logs: Path,
    redact: Callable[[str], str],
) -> tuple[tuple[StepResult, ...], dict[str, str]]:
    """Run every step in order and stop at the first failure.

    The output of each step that runs is written to ``<logs>/<step>.log``,
    with the paths replaced by ``redact``. The steps after a failure are
    reported as not run. Return the result of every step and the compiler
    identifications that the configuration of the examples reported.
    """
    environment = smoke_environment()
    results: list[StepResult] = []
    compilers: dict[str, str] = {}
    failed = False
    for command in smoke_commands(layout):
        if failed:
            results.append(
                StepResult(command.step, command.args, command.program, Outcome.NOT_RUN)
            )
            continue
        prefix = toolchain.cmake if command.program == "cmake" else toolchain.ctest
        log = logs / f"{command.step.value}.log"
        returncode, output, problem = _run_logged(
            [*prefix, *command.args],
            command,
            log,
            environment,
        )
        if problem is None and command.step is Step.EXAMPLES_CONFIGURE:
            compilers = dict(_COMPILER.findall(output))
            problem = package_problem(layout)
        if problem is None and command.step is Step.EXAMPLES_OUTPUT:
            problem = _check_examples(output, layout, log, environment)
        _redact_file(log, redact)
        outcome = Outcome.PASSED if problem is None else Outcome.FAILED
        failed = problem is not None
        results.append(
            StepResult(
                command.step,
                command.args,
                command.program,
                outcome,
                returncode,
                problem,
            )
        )
    return tuple(results), compilers


def package_problem(layout: Layout) -> str | None:
    """Return why the examples did not use the package that the smoke installed.

    The configuration of the examples records the package it found as
    ``OpenTLV_DIR`` in its ``CMakeCache.txt``. It must be inside the
    installation prefix of the smoke, so that an OpenTLV package installed
    elsewhere on the system can never satisfy the smoke.
    """
    cache = layout.examples / "CMakeCache.txt"
    try:
        text = cache.read_text(encoding="utf-8", errors="replace")
    except OSError as error:
        return (
            f"the CMake cache of the examples cannot be read: {error.strerror or error}"
        )
    match = _PACKAGE_DIRECTORY.search(text)
    if match is None or not match.group(1):
        return "the examples did not record which OpenTLV package they found"
    found = Path(match.group(1))
    if not _is_inside(found, layout.install):
        return (
            f"the examples found the OpenTLV package in {found}, not in the "
            f"package that the smoke installed in {layout.install}"
        )
    return None


def collect_smoke(
    root: Path,
    scenario: Scenario,
    transport: Transport = DEFAULT_TRANSPORT,
    *,
    output: Path,
    git: Path | None = None,
    cmake: Path | None = None,
    toolchain: Toolchain | None = None,
    search_path: str | None = None,
    base: Path | None = None,
) -> SmokeEvidence:
    """Verify the pinned Core checkout of ``scenario`` and run the smoke on it.

    ``git``, ``cmake``, and ``search_path`` locate Git and CMake; a given
    ``toolchain`` is used instead of looking for CMake. ``base`` is the
    directory in which the temporary directories are created, by default
    the system temporary directory. The log of each step is written to
    ``<output>/logs/<step>.log``, after the logs of an earlier run are
    removed. Nothing else outside the temporary directories is changed, and
    they are removed before this function returns.
    """
    host = root.resolve()
    logs = output / LOG_DIRECTORY
    diagnostics: list[Diagnostic] = []
    plan: IntegrationPlan | None = None
    found: Git | None = None
    try:
        plan = plan_integration(host, transport, git=git, search_path=search_path)
        found = plan.git
    except IntegrationError as error:
        diagnostics.extend(error.diagnostics)
        try:
            found = discover_git(git, search_path=search_path)
        except GitError:
            found = None

    workspace = (
        WorkspaceEvidence(checked=False)
        if found is None
        else inspect_workspace(host, found.executable)
    )
    if workspace.problem is not None:
        diagnostics.append(Diagnostic(HOST_SOURCE, str(host), workspace.problem))

    unavailable: Diagnostic | None = None
    if toolchain is None:
        try:
            toolchain = discover_toolchain(cmake, search_path=search_path)
        except ToolchainError as error:
            unavailable = Diagnostic(CMAKE_SOURCE, None, str(error))
            diagnostics.append(unavailable)

    for step in Step:
        log = logs / f"{step.value}.log"
        try:
            log.unlink(missing_ok=True)
        except OSError as error:
            diagnostics.append(
                Diagnostic(
                    SMOKE_SOURCE,
                    str(log),
                    f"the log of an earlier run cannot be removed: "
                    f"{error.strerror or error}",
                )
            )
            break

    component = None if plan is None else core_component(plan.components)
    if plan is not None and component is None:
        diagnostics.append(
            Diagnostic(
                SMOKE_SOURCE,
                None,
                f"the manifest pins no {CORE_IDENTITY}, so the smoke has no "
                f"Core source",
            )
        )
    evidence = SmokeEvidence(
        scenario,
        host,
        found,
        workspace,
        component,
        None,
        None,
        toolchain,
        unavailable,
        (),
        {},
        None,
        (),
        temporary=base,
    )
    if plan is None or component is None:
        return replace(evidence, diagnostics=tuple(diagnostics))

    core_plan = replace(plan, components=(component,))
    if scenario is Scenario.SIBLING:
        selection = select_siblings(core_plan)
        return _smoke_checkout(
            evidence,
            selection.checkouts[0],
            selection.directory,
            plan.git,
            logs,
            diagnostics,
        )
    try:
        with remote_checkouts(core_plan, base=base) as selection:
            result = _smoke_checkout(
                evidence,
                selection.checkouts[0],
                selection.directory,
                plan.git,
                logs,
                diagnostics,
            )
    except IntegrationError as error:
        # The temporary checkout directory could not be created or removed.
        diagnostics.extend(error.diagnostics)
        return replace(evidence, diagnostics=tuple(diagnostics))
    return result


def core_component(components: Sequence[Component]) -> Component | None:
    """Return the pinned Core repository among ``components``, or ``None``."""
    for component in components:
        if component.repository.identity.casefold() == CORE_IDENTITY.casefold():
            return component
    return None


def smoke_redactor(evidence: SmokeEvidence) -> Callable[[str], str]:
    """Return a function that replaces the absolute paths of a run in text.

    Paths are replaced as in a provenance report, and the temporary
    directory of the smoke becomes ``<smoke>``. Paths written with ``/`` on
    Windows, as CMake writes them, are replaced as well.
    """
    extra = [] if evidence.work is None else [(evidence.work, SMOKE_PLACEHOLDER)]
    return make_redactor(
        evidence.host,
        evidence.directory,
        evidence.temporary,
        extra,
        forward_slashes=True,
    )


def build_smoke_report(evidence: SmokeEvidence) -> dict[str, Any]:
    """Return the smoke report of ``evidence`` as JSON-compatible data."""
    redact = smoke_redactor(evidence)
    workspace = evidence.workspace
    toolchain = evidence.toolchain
    return {
        "schema": SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "status": evidence.status.value,
        "scenario": evidence.scenario.value,
        "workspace": {
            "revision": workspace.revision,
            "status": workspace.status.value,
            "checks": {
                check.value: workspace.outcome(check).value
                for check in WORKSPACE_CHECKS
            },
            "problem": None if workspace.problem is None else redact(workspace.problem),
        },
        "repository": (
            None
            if evidence.component is None
            else repository_entry(evidence.component, evidence.checkout, redact)
        ),
        "toolchain": {
            "system": platform.system() or None,
            "machine": platform.machine() or None,
            "cmake": None if toolchain is None else toolchain.version,
            "c_compiler": evidence.compilers.get("C"),
            "cxx_compiler": evidence.compilers.get("CXX"),
        },
        "steps": [_step_entry(step, evidence.steps, redact) for step in Step],
        "source_unchanged": evidence.unchanged,
        "problems": [
            {
                "source": item.source,
                "location": None if item.location is None else redact(item.location),
                "message": redact(item.message),
            }
            for item in evidence.diagnostics
        ],
    }


def _smoke_checkout(
    evidence: SmokeEvidence,
    checkout: SelectedCheckout,
    directory: Path,
    git: Git,
    logs: Path,
    diagnostics: list[Diagnostic],
) -> SmokeEvidence:
    """Run the steps on ``checkout`` if it was verified, and verify it again."""
    if checkout.diagnostic is not None:
        diagnostics.append(checkout.diagnostic)
    evidence = replace(evidence, checkout=checkout, directory=directory)
    toolchain = evidence.toolchain
    if checkout.problem is not None or toolchain is None:
        return replace(evidence, diagnostics=tuple(diagnostics))
    try:
        work = Path(
            tempfile.mkdtemp(prefix=TEMPORARY_PREFIX, dir=evidence.temporary)
        ).resolve()
    except OSError as error:
        location = None if evidence.temporary is None else str(evidence.temporary)
        diagnostics.append(
            Diagnostic(
                TEMPORARY_SOURCE,
                location,
                f"cannot be created: {error.strerror or error}",
            )
        )
        return replace(evidence, diagnostics=tuple(diagnostics))
    evidence = replace(evidence, work=work)
    try:
        logs.mkdir(parents=True, exist_ok=True)
        steps, compilers = run_steps(
            toolchain, Layout(checkout.path, work), logs, smoke_redactor(evidence)
        )
    except OSError as error:
        steps, compilers = (), {}
        diagnostics.append(
            Diagnostic(
                SMOKE_SOURCE,
                str(logs),
                f"the logs cannot be written: {error.strerror or error}",
            )
        )
    finally:
        try:
            remove_tree(work)
        except IntegrationError as error:
            diagnostics.extend(error.diagnostics)
    for result in steps:
        if result.problem is not None:
            diagnostics.append(
                Diagnostic(SMOKE_SOURCE, result.step.value, result.problem)
            )
    component = checkout.component
    again = verify(
        Target(component.repository, checkout.path, component.url),
        component.revision,
        git.executable,
    )
    unchanged = again.verified
    if not unchanged:
        diagnostics.append(
            Diagnostic(
                component.repository.identity,
                str(checkout.path),
                f"failed verification after the smoke, so a step changed the "
                f"checkout: {again.status.problem or 'the checkout is gone'}",
            )
        )
    return replace(
        evidence,
        steps=steps,
        compilers=compilers,
        unchanged=unchanged,
        diagnostics=tuple(diagnostics),
    )


def _run_logged(
    command: list[str],
    step: Command,
    log: Path,
    environment: dict[str, str],
) -> tuple[int | None, str, str | None]:
    """Run ``command`` with its output in ``log``; return status, output, problem."""
    shown = " ".join([step.program, *step.args])
    header = f"$ {shown}\n"
    timeout = TIMEOUTS[step.step]
    with log.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write(header)
        stream.flush()
        try:
            completed = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                stdout=stream,
                stderr=subprocess.STDOUT,
                cwd=step.directory,
                env=environment,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            stream.write(f"\nThe step did not finish within {timeout} seconds.\n")
            return (
                None,
                "",
                _with_log(
                    f"{step.program} did not finish within {timeout} seconds", log
                ),
            )
        except OSError as error:
            stream.write(f"\nThe step cannot be started: {error.strerror or error}\n")
            return None, "", f"{step.program} cannot be run: {error.strerror or error}"
    output = log.read_text(encoding="utf-8", errors="replace")[len(header) :]
    if completed.returncode != 0:
        return (
            completed.returncode,
            output,
            _with_log(
                f"{step.program} failed with exit status {completed.returncode}", log
            ),
        )
    return completed.returncode, output, None


def _check_examples(
    output: str, layout: Layout, log: Path, environment: dict[str, str]
) -> str | None:
    """Run each listed example test and compare its output with the README."""
    tests, problem = _listed_tests(output)
    if problem is not None:
        return _with_log(problem, log)
    problems: list[str] = []
    with log.open("a", encoding="utf-8", newline="\n") as stream:
        for name in EXPECTED_OUTPUT:
            command, directory = tests[name]
            stream.write(f"\n$ {name}\n")
            stream.flush()
            try:
                completed = subprocess.run(
                    command,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    encoding="utf-8",
                    errors="replace",
                    cwd=directory or layout.examples,
                    env=environment,
                    timeout=PROGRAM_TIMEOUT_SECONDS,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                problems.append(
                    f"test {name} did not finish within {PROGRAM_TIMEOUT_SECONDS} "
                    f"seconds"
                )
                continue
            except OSError as error:
                problems.append(f"test {name} cannot be run: {error.strerror or error}")
                continue
            stream.write(completed.stdout + completed.stderr)
            stream.write(f"exit status {completed.returncode}\n")
            lines = [line.rstrip() for line in completed.stdout.splitlines()]
            expected = EXPECTED_OUTPUT[name]
            if completed.returncode != 0:
                problems.append(
                    f"test {name} failed with exit status {completed.returncode}"
                )
            elif lines != [expected]:
                printed = "\n".join(lines)[:200]
                problems.append(
                    f"test {name} printed {printed!r}, not the documented {expected!r}"
                )
    if problems:
        return _with_log("; ".join(problems), log)
    return None


def _listed_tests(
    output: str,
) -> tuple[dict[str, tuple[list[str], str | None]], str | None]:
    """Parse ``ctest --show-only=json-v1`` output into commands by test name."""
    start = output.find("{")
    try:
        data = json.loads(output[start:]) if start >= 0 else None
    except ValueError:
        data = None
    tests = data.get("tests") if isinstance(data, dict) else None
    if not isinstance(tests, list):
        return {}, "ctest did not list the example tests as JSON"
    found: dict[str, tuple[list[str], str | None]] = {}
    names: list[str] = []
    for item in tests:
        name = item.get("name") if isinstance(item, dict) else None
        command = item.get("command") if isinstance(item, dict) else None
        if (
            not isinstance(name, str)
            or not isinstance(command, list)
            or not command
            or not all(isinstance(part, str) and part for part in command)
        ):
            return {}, "ctest listed a test without a name or a command"
        directory = None
        for prop in item.get("properties") or ():
            if (
                isinstance(prop, dict)
                and prop.get("name") == "WORKING_DIRECTORY"
                and isinstance(prop.get("value"), str)
            ):
                directory = prop["value"]
        names.append(name)
        found[name] = (command, directory)
    if sorted(names) != sorted(EXPECTED_OUTPUT):
        return {}, (
            f"the examples define the tests {sorted(names)}, not the documented "
            f"{sorted(EXPECTED_OUTPUT)}"
        )
    return found, None


def _redact_file(log: Path, redact: Callable[[str], str]) -> None:
    text = log.read_text(encoding="utf-8", errors="replace")
    log.write_text(redact(text), encoding="utf-8", newline="\n")


def _with_log(problem: str, log: Path) -> str:
    return f"{problem}; see {LOG_DIRECTORY}/{log.name}"


def _step_entry(
    step: Step, results: Sequence[StepResult], redact: Callable[[str], str]
) -> dict[str, Any]:
    result = next((item for item in results if item.step is step), None)
    if result is None:
        return {
            "name": step.value,
            "outcome": Outcome.NOT_RUN.value,
            "exit_status": None,
            "command": None,
            "log": None,
            "problem": None,
        }
    ran = result.outcome is not Outcome.NOT_RUN
    return {
        "name": step.value,
        "outcome": result.outcome.value,
        "exit_status": result.returncode,
        "command": (
            [result.program, *(redact(arg) for arg in result.args)] if ran else None
        ),
        "log": f"{LOG_DIRECTORY}/{step.value}.log" if ran else None,
        "problem": None if result.problem is None else redact(result.problem),
    }


def _is_inside(path: Path, directory: Path) -> bool:
    try:
        return path.resolve().is_relative_to(directory.resolve())
    except OSError:
        return False
