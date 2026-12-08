# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Run full integration: check both pinned integration scenarios.

Runs scripts/check_integration.py for the sibling scenario and then for
the remote scenario, as described in the "Full integration" section of
docs/integration.md. Each check prints its own results and writes its
provenance report to build/integration/full/<scenario>.json in the host
checkout, or to the directory given with --output. A failed scenario does
not stop the next one. With --core-smoke, scripts/run_core_smoke.py then
runs in the chosen scenario and writes its report and logs to
core-smoke/ in the same directory.

The reports are then checked: each must be new, follow its documented
format, and agree with the exit status of its run, and all of them must
record the same workspace revision and pins. The coverage of each pinned
repository is printed: checkout provenance only, unless the Core smoke
passed for Core. The aggregated report, full-integration.json in the same
directory, records the identity of the run, the outcome and duration of
each run, the pinned and actual revisions, the coverage, and every
problem. Existing checkouts are never changed.

Exit status: 0 if both scenarios passed, a requested Core smoke passed,
and all evidence was accepted; 1 if a scenario or the smoke failed or was
unavailable, evidence is missing or inconsistent, a pinned repository has
no known runtime contract, or the aggregated report cannot be written;
and 2 for a usage error.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from opentlv_workspace.full_integration import (
    OUTPUT_DIRECTORY,
    SCENARIOS,
    SMOKE_DIRECTORY,
    FullResult,
    ScenarioOutcome,
    ScenarioResult,
    SmokeOutcome,
    SmokeResult,
    remove_report,
    run_full_integration,
)
from opentlv_workspace.full_report import REPORT_NAME, build_full_report
from opentlv_workspace.provenance import write_report
from opentlv_workspace.remotes import DEFAULT_TRANSPORT, Transport
from opentlv_workspace.selection import Scenario

DEFAULT_ROOT = Path(__file__).resolve().parent.parent


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Check the sibling and the remote pinned integration scenarios "
            "and their provenance reports, optionally run the Core smoke, "
            "and write an aggregated report. Existing checkouts are never "
            "changed."
        )
    )
    parser.add_argument(
        "--transport",
        choices=[transport.value for transport in Transport],
        default=DEFAULT_TRANSPORT.value,
        help=(
            "transport for the remote URLs of the remote scenario "
            f"(default: {DEFAULT_TRANSPORT.value})"
        ),
    )
    parser.add_argument(
        "--core-smoke",
        choices=[scenario.value for scenario in Scenario],
        metavar="SCENARIO",
        help=(
            "also run the Core smoke in this scenario, sibling or remote, "
            "after both scenarios (default: do not run it)"
        ),
    )
    parser.add_argument(
        "--cmake",
        type=Path,
        metavar="PATH",
        help=(
            "CMake executable of the Core smoke; CTest must be next to it "
            "(default: search the absolute PATH directories)"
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
            "directory for the <scenario>.json reports, the core-smoke/ "
            f"results, and {REPORT_NAME}, replacing those of an earlier run "
            f"(default: {OUTPUT_DIRECTORY.as_posix()} in the host checkout)"
        ),
    )
    args = parser.parse_args(argv)
    if not args.root.is_dir():
        parser.error(f"--root {args.root} is not a directory")
    if args.cmake is not None and args.core_smoke is None:
        parser.error("--cmake is used only by the Core smoke; add --core-smoke")
    root = args.root.resolve()
    output = (
        args.output if args.output is not None else root / OUTPUT_DIRECTORY
    ).absolute()
    aggregated = output / REPORT_NAME
    transport = Transport(args.transport)
    core_smoke = None if args.core_smoke is None else Scenario(args.core_smoke)

    # An aggregated report of an earlier run must never outlive a run that
    # cannot replace it.
    try:
        remove_report(aggregated)
    except OSError as error:
        print(
            f"error: {aggregated}: the aggregated report of an earlier run cannot "
            f"be removed: {error.strerror or error}; nothing was run",
            file=sys.stderr,
        )
        return 1

    def announce(scenario: Scenario) -> None:
        position = SCENARIOS.index(scenario) + 1
        print(f"== Scenario {position} of {len(SCENARIOS)}: {scenario.value} ==")
        _flush()

    def announce_smoke(scenario: Scenario) -> None:
        print(f"== Core smoke: {scenario.value} ==")
        _flush()

    result = run_full_integration(
        root,
        output,
        transport,
        git=args.git,
        announce=announce,
        core_smoke=core_smoke,
        cmake=args.cmake,
        announce_smoke=announce_smoke,
    )

    print("== Full integration ==")
    print(f"Host checkout: {root}")
    for scenario_result in result.scenarios:
        print(f"  {scenario_result.scenario.value}: {_describe(scenario_result)}")
    if result.smoke is None:
        print(f"  {SMOKE_DIRECTORY}: {SmokeOutcome.NOT_REQUESTED.value}")
    else:
        print(
            f"  {SMOKE_DIRECTORY} ({result.smoke.scenario.value}): "
            f"{_describe(result.smoke)}"
        )
    _print_coverage(result)
    for scenario_result in result.scenarios:
        for problem in scenario_result.problems:
            print(
                f"error: {scenario_result.scenario.value} scenario: "
                f"{scenario_result.report_path}: {problem}",
                file=sys.stderr,
            )
    if result.smoke is not None:
        for problem in result.smoke.problems:
            print(
                f"error: core smoke: {result.smoke.report_path}: {problem}",
                file=sys.stderr,
            )
    for problem in result.problems:
        print(f"error: {problem}", file=sys.stderr)

    written = True
    try:
        write_report(aggregated, build_full_report(result, root, output, transport))
    except OSError as error:
        written = False
        print(
            f"error: {aggregated}: the aggregated report cannot be written: "
            f"{error.strerror or error}",
            file=sys.stderr,
        )
    else:
        print(f"Aggregated report: {aggregated}")

    if result.passed and written:
        smoke = "" if result.smoke is None else ", and the Core smoke passed"
        print(
            f"Full integration passed: both scenarios passed{smoke}. Reports: {output}"
        )
        return 0
    not_passed = sum(
        1
        for scenario_result in result.scenarios
        if scenario_result.outcome is not ScenarioOutcome.PASSED
    )
    rejected = sum(
        1
        for scenario_result in result.scenarios
        if scenario_result.outcome is ScenarioOutcome.REJECTED
    )
    smoke = (
        ""
        if result.smoke is None
        else f" The Core smoke {_SMOKE_VERDICTS[result.smoke.outcome]}."
    )
    unwritten = "" if written else " The aggregated report was not written."
    print(
        f"Full integration failed: {not_passed} of {len(SCENARIOS)} scenarios did "
        f"not pass, {rejected} with rejected evidence, and "
        f"{len(result.problems)} problem(s) across the scenarios.{smoke}{unwritten} "
        f"Existing checkouts were not changed; see the reports in {output}.",
        file=sys.stderr,
    )
    return 1


_SMOKE_VERDICTS = {
    SmokeOutcome.PASSED: "passed",
    SmokeOutcome.FAILED: "failed",
    SmokeOutcome.UNAVAILABLE: (
        "was unavailable, which is never success: there is no runtime coverage"
    ),
    SmokeOutcome.REJECTED: "left evidence that was rejected",
}


def _print_coverage(result: FullResult) -> None:
    if not result.coverage:
        print("Coverage: unknown, because the pinned repositories cannot be resolved")
        return
    if result.smoke is None:
        print("Coverage: checkout provenance only; nothing from a checkout was run")
    else:
        print(
            "Coverage: checkout provenance, and runtime coverage only from a "
            f"passed Core smoke ({result.smoke.scenario.value})"
        )
    for item in result.coverage:
        print(f"  {item.directory} ({item.repository}): {item.summary}")


def _describe(result: ScenarioResult | SmokeResult) -> str:
    ran = "not run" if result.returncode is None else f"exit status {result.returncode}"
    report = (
        f"report {result.report_path}"
        if result.returncode is not None and result.report_path.is_file()
        else "no report"
    )
    return f"{result.outcome.value} ({ran}), {report}"


def _flush() -> None:
    # The checks write to the same streams; keep the output in order.
    sys.stdout.flush()
    sys.stderr.flush()


if __name__ == "__main__":
    sys.exit(main())
