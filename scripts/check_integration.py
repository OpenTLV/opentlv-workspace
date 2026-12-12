# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Verify the pinned integration checkouts and write a provenance report.

Finds the host checkout from the location of this script, resolves the
integration plan from .gitmodules and the Gitlinks of HEAD, records the
workspace revision, and selects and verifies the checkout of every pinned
repository in the chosen scenario, as described in the "Checkout
scenarios" section of docs/integration.md:

- existing: the initialized submodule checkouts under repos/, which are
  only inspected and never changed or initialized.
- remote: fresh checkouts of the pinned commits in a temporary directory,
  which is removed before the script exits.

The script prints one result per repository and writes a JSON provenance
report, as described in the "Provenance reports" section, also when a
check fails. Runtime integration is not part of this script.

Exit status: 0 if the workspace revision and every checkout were verified
and the report was written, 1 if a check failed or the report cannot be
written, and 2 for a usage error.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from opentlv_workspace.provenance import (
    EvidenceStatus,
    build_report,
    collect_evidence,
    write_report,
)
from opentlv_workspace.remotes import DEFAULT_TRANSPORT, Transport
from opentlv_workspace.selection import Scenario

DEFAULT_ROOT = Path(__file__).resolve().parent.parent
REPORT_DIRECTORY = Path("build") / "integration"

_STATUS_LABELS = {
    EvidenceStatus.VERIFIED: "verified",
    EvidenceStatus.FAILED: "failed",
    EvidenceStatus.NOT_CHECKED: "not checked",
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Verify the checkouts that pinned integration uses and write a "
            "provenance report. Existing checkouts are never changed."
        )
    )
    parser.add_argument(
        "scenario",
        choices=[scenario.value for scenario in Scenario],
        help=(
            "existing: verify the initialized submodule checkouts under repos/; "
            "remote: check out the pinned commits into a temporary directory"
        ),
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
        "--report",
        type=Path,
        metavar="PATH",
        help=(
            "where to write the JSON report, replacing an existing file "
            f"(default: {REPORT_DIRECTORY.as_posix()}/<scenario>.json in the "
            "host checkout)"
        ),
    )
    args = parser.parse_args(argv)
    if not args.root.is_dir():
        parser.error(f"--root {args.root} is not a directory")
    scenario = Scenario(args.scenario)
    report_path = (
        args.report
        if args.report is not None
        else args.root.resolve() / REPORT_DIRECTORY / f"{scenario.value}.json"
    ).absolute()

    evidence = collect_evidence(
        args.root, scenario, Transport(args.transport), git=args.git
    )
    report = build_report(evidence)

    print(f"Host checkout: {evidence.host}")
    print(f"Scenario: {scenario.value}")
    if evidence.git is not None:
        print(f"Git: {evidence.git.executable} (version {evidence.git.version})")
    if evidence.directory is not None:
        removed = ", removed" if scenario is Scenario.REMOTE else ""
        print(f"Checkouts: {evidence.directory}{removed}")
    workspace = report["workspace"]
    print(
        f"Workspace revision: {workspace['revision'] or 'not recorded'} "
        f"({_STATUS_LABELS[EvidenceStatus(workspace['status'])]})"
    )
    print("Managed repositories:")
    entries = report["repositories"]
    for entry in entries:
        expected, actual = entry["expected"], entry["actual"]
        print(f"  {expected['repository']}")
        print(f"    pinned: {expected['revision']}")
        print(f"    actual: {actual['revision'] or 'not recorded'}")
        print(f"    status: {_STATUS_LABELS[EvidenceStatus(entry['status'])]}")
    counts = {
        status: sum(1 for entry in entries if entry["status"] == status.value)
        for status in EvidenceStatus
    }
    print(
        f"Checked {len(entries)} managed repositories: "
        f"{counts[EvidenceStatus.VERIFIED]} verified, "
        f"{counts[EvidenceStatus.FAILED]} failed, "
        f"{counts[EvidenceStatus.NOT_CHECKED]} not checked."
    )

    for diagnostic in evidence.diagnostics:
        print(f"error: {diagnostic}", file=sys.stderr)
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
    if not evidence.passed:
        print(
            f"Pinned integration checkouts failed: {len(evidence.diagnostics)} "
            f"problem(s) found. Existing checkouts were not changed; see "
            f"{report_path}.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
