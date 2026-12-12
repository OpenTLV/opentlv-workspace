# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Run the minimal Core integration smoke at the pinned Core revision.

Finds the host checkout from the location of this script, verifies the
workspace revision and the pinned Core checkout of the chosen scenario,
and builds, installs, and consumes the Core library from that checkout
with the commands that the Core README documents, as described in the
"Core smoke" section of docs/integration.md:

- existing: the initialized Core submodule checkout under repos/, which is
  only read and never changed.
- remote: a fresh checkout of the pinned Core commit in a temporary
  directory, which is removed before the script exits.

Every build directory and the installation prefix are in a temporary
directory, which is removed before the script exits. The script prints
the outcome of each step, keeps the output of each step in a log file, and
writes a JSON report, also when the smoke fails or cannot run.

Exit status: 0 if the smoke passed, 1 if a check or a step failed or the
report cannot be written, 2 for a usage error, and 3 if CMake is missing
or too old, so the smoke could not run.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from opentlv_workspace.core_smoke import (
    LOG_DIRECTORY,
    SmokeStatus,
    build_smoke_report,
    collect_smoke,
)
from opentlv_workspace.provenance import write_report
from opentlv_workspace.remotes import DEFAULT_TRANSPORT, Transport
from opentlv_workspace.selection import Scenario
from opentlv_workspace.verification import Outcome

DEFAULT_ROOT = Path(__file__).resolve().parent.parent
OUTPUT_DIRECTORY = Path("build") / "integration" / "core-smoke"
REPORT_NAME = "report.json"

UNAVAILABLE_EXIT = 3

# Lines of a failed step's log that are printed on standard error.
LOG_TAIL_LINES = 20


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Build, install, and consume the pinned Core revision with the "
            "commands that its README documents. Existing checkouts are never "
            "changed."
        )
    )
    parser.add_argument(
        "scenario",
        choices=[scenario.value for scenario in Scenario],
        help=(
            "existing: use the initialized Core submodule checkout under repos/; "
            "remote: check out the pinned Core commit into a temporary directory"
        ),
    )
    parser.add_argument(
        "--transport",
        choices=[transport.value for transport in Transport],
        default=DEFAULT_TRANSPORT.value,
        help=(
            "transport for the remote URL of the remote scenario "
            f"(default: {DEFAULT_TRANSPORT.value})"
        ),
    )
    parser.add_argument(
        "--cmake",
        type=Path,
        metavar="PATH",
        help=(
            "CMake executable to use; CTest must be next to it (default: search "
            "the absolute PATH directories)"
        ),
    )
    parser.add_argument(
        "--git",
        type=Path,
        metavar="PATH",
        help="Git executable to use (default: search the absolute PATH directories)",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=DEFAULT_ROOT,
        help="host checkout to integrate (default: the checkout of this script)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        metavar="DIR",
        help=(
            f"directory for {REPORT_NAME} and the {LOG_DIRECTORY}/ of the steps, "
            f"replacing those of an earlier run (default: "
            f"{OUTPUT_DIRECTORY.as_posix()}/<scenario> in the host checkout)"
        ),
    )
    args = parser.parse_args(argv)
    if not args.root.is_dir():
        parser.error(f"--root {args.root} is not a directory")
    scenario = Scenario(args.scenario)
    output = (
        args.output
        if args.output is not None
        else args.root.resolve() / OUTPUT_DIRECTORY / scenario.value
    ).absolute()
    report_path = output / REPORT_NAME

    evidence = collect_smoke(
        args.root,
        scenario,
        Transport(args.transport),
        output=output,
        git=args.git,
        cmake=args.cmake,
    )
    report = build_smoke_report(evidence)

    print(f"Host checkout: {evidence.host}")
    print(f"Scenario: {scenario.value}")
    if evidence.toolchain is not None:
        print(
            f"CMake: {evidence.toolchain.cmake[-1]} "
            f"(version {evidence.toolchain.version})"
        )
    workspace = report["workspace"]
    print(f"Workspace revision: {workspace['revision'] or 'not recorded'}")
    repository = report["repository"]
    if repository is not None:
        location = "" if evidence.checkout is None else f" at {evidence.checkout.path}"
        removed = ", removed" if scenario is Scenario.REMOTE else ""
        print(
            f"Core checkout: {repository['expected']['repository']}{location}{removed}"
        )
        print(f"  pinned: {repository['expected']['revision']}")
        print(f"  actual: {repository['actual']['revision'] or 'not recorded'}")
        print(f"  status: {repository['status']}")
    toolchain = report["toolchain"]
    for language, key in (("C", "c_compiler"), ("C++", "cxx_compiler")):
        if toolchain[key] is not None:
            print(f"{language} compiler: {toolchain[key]}")
    print("Steps:")
    for step in report["steps"]:
        status = step["outcome"]
        if step["exit_status"] is not None:
            status += f" (exit status {step['exit_status']})"
        print(f"  {step['name']}: {status}")

    for diagnostic in evidence.diagnostics:
        print(f"error: {diagnostic}", file=sys.stderr)
    for result in evidence.steps:
        if result.outcome is Outcome.FAILED:
            _print_log_tail(output / LOG_DIRECTORY / f"{result.step.value}.log")
    try:
        write_report(report_path, report)
    except OSError as error:
        print(
            f"error: {report_path}: the report cannot be written: "
            f"{error.strerror or error}",
            file=sys.stderr,
        )
        return 1
    print(f"Report: {report_path}")
    status = evidence.status
    if status is SmokeStatus.PASSED:
        print("Core smoke passed.")
        return 0
    if status is SmokeStatus.UNAVAILABLE:
        print(
            f"Core smoke unavailable: CMake cannot run it, so there is no runtime "
            f"coverage. See {report_path}.",
            file=sys.stderr,
        )
        return UNAVAILABLE_EXIT
    print(
        f"Core smoke failed: {len(evidence.diagnostics)} problem(s) found. "
        f"Existing checkouts were not changed; see {report_path}.",
        file=sys.stderr,
    )
    return 1


def _print_log_tail(log: Path) -> None:
    try:
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return
    print(f"Last lines of {log}:", file=sys.stderr)
    for line in lines[-LOG_TAIL_LINES:]:
        print(f"  {line}", file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
