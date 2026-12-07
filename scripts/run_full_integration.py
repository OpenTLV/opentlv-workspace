# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Run full integration: check both pinned integration scenarios.

Runs scripts/check_integration.py for the sibling scenario and then for
the remote scenario, as described in the "Full integration" section of
docs/integration.md. Each check prints its own results and writes its
provenance report to build/integration/full/<scenario>.json in the host
checkout, or to the directory given with --output. A failed scenario does
not stop the next one.

The reports are then checked: each must be new, follow the provenance
report format, and agree with the exit status of its check, and both must
record the same workspace revision and pins. The coverage of each pinned
repository is printed: checkout provenance only, because nothing from a
checkout is run, with its runtime contract. Existing checkouts are never
changed.

Exit status: 0 if both scenarios passed and their evidence was accepted,
1 if a scenario failed, its evidence is missing or inconsistent, or a
pinned repository has no known runtime contract, and 2 for a usage error.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from opentlv_workspace.full_integration import (
    OUTPUT_DIRECTORY,
    SCENARIOS,
    ScenarioOutcome,
    ScenarioResult,
    run_full_integration,
)
from opentlv_workspace.remotes import DEFAULT_TRANSPORT, Transport
from opentlv_workspace.selection import Scenario

DEFAULT_ROOT = Path(__file__).resolve().parent.parent


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Check the sibling and the remote pinned integration scenarios "
            "and their provenance reports. Existing checkouts are never "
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
            "directory for the <scenario>.json reports, replacing earlier "
            f"reports (default: {OUTPUT_DIRECTORY.as_posix()} in the host "
            "checkout)"
        ),
    )
    args = parser.parse_args(argv)
    if not args.root.is_dir():
        parser.error(f"--root {args.root} is not a directory")
    root = args.root.resolve()
    output = (
        args.output if args.output is not None else root / OUTPUT_DIRECTORY
    ).absolute()

    def announce(scenario: Scenario) -> None:
        position = SCENARIOS.index(scenario) + 1
        print(f"== Scenario {position} of {len(SCENARIOS)}: {scenario.value} ==")
        # The check writes to the same streams; keep the output in order.
        sys.stdout.flush()
        sys.stderr.flush()

    result = run_full_integration(
        root, output, Transport(args.transport), git=args.git, announce=announce
    )

    print("== Full integration ==")
    print(f"Host checkout: {root}")
    for scenario_result in result.scenarios:
        print(f"  {scenario_result.scenario.value}: {_describe(scenario_result)}")
    if result.coverage:
        print("Coverage: checkout provenance only; nothing from a checkout was run")
        for item in result.coverage:
            print(f"  {item.directory} ({item.repository}): {item.summary}")
    else:
        print("Coverage: unknown, because the pinned repositories cannot be resolved")
    for scenario_result in result.scenarios:
        for problem in scenario_result.problems:
            print(
                f"error: {scenario_result.scenario.value} scenario: {problem}",
                file=sys.stderr,
            )
    for problem in result.problems:
        print(f"error: {problem}", file=sys.stderr)

    if result.passed:
        print(f"Full integration passed: both scenarios passed. Reports: {output}")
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
    print(
        f"Full integration failed: {not_passed} of {len(SCENARIOS)} scenarios did "
        f"not pass, {rejected} with rejected evidence, and "
        f"{len(result.problems)} problem(s) across the scenarios. Existing "
        f"checkouts were not changed; see the reports in {output}.",
        file=sys.stderr,
    )
    return 1


def _describe(result: ScenarioResult) -> str:
    ran = "not run" if result.returncode is None else f"exit status {result.returncode}"
    report = (
        f"report {result.report_path}" if result.report_path.is_file() else "no report"
    )
    return f"{result.outcome.value} ({ran}), {report}"


if __name__ == "__main__":
    sys.exit(main())
