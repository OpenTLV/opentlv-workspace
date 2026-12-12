# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Check the Full integration evidence of a Workspace release candidate.

The release workflow runs this script in its read-only release-gate job,
as described in the "Release gate" section of docs/ci.md. It checks the
workflow run, its jobs, and its artifacts, as the workflow saved them from
the GitHub API, and the reports of the downloaded artifacts. The reports
are checked with the independent report oracles of tests/support.py in the
checkout of this script and with the checks of full integration. If
everything passes, it writes one release snapshot per Full integration
run, snapshot-remote.json and snapshot-existing.json, by default to
build/release/ in the candidate checkout.

The script contacts no server and changes no checkout. It writes only the
snapshots, and writes nothing if a check fails.

Exit status: 0 if the candidate passed the gate and the snapshots were
written, 1 if a check failed or a snapshot cannot be written, and 2 for a
usage error.
"""

from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path

from opentlv_workspace.provenance import write_report
from opentlv_workspace.release_gate import (
    Oracles,
    check_release_gate,
    required_artifacts,
    required_jobs,
    snapshot_name,
)
from opentlv_workspace.submodules import revision_problem

DEFAULT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT = Path("build") / "release"
ORACLES = DEFAULT_ROOT / "tests" / "support.py"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Check that a release workflow run holds passed Full integration "
            "evidence of exactly the candidate commit, and write its release "
            "snapshots. No checkout is changed."
        )
    )
    parser.add_argument(
        "--revision",
        required=True,
        metavar="SHA",
        help="the full commit SHA of the candidate",
    )
    parser.add_argument(
        "--run-id",
        required=True,
        type=int,
        metavar="ID",
        help="the ID of the release workflow run",
    )
    for option, meaning in (
        ("--run", "the workflow run"),
        ("--jobs", "the latest jobs of the run"),
        ("--artifacts", "the artifacts of the run"),
    ):
        parser.add_argument(
            option,
            required=True,
            type=Path,
            metavar="PATH",
            help=f"the GitHub API response for {meaning}",
        )
    parser.add_argument(
        "--evidence",
        required=True,
        type=Path,
        metavar="DIRECTORY",
        help="the directory with one downloaded directory per artifact",
    )
    parser.add_argument(
        "--output",
        type=Path,
        metavar="DIRECTORY",
        help=(
            "where to write the snapshots, replacing existing files "
            f"(default: {DEFAULT_OUTPUT.as_posix()} in the candidate checkout)"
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
        help="candidate checkout (default: the checkout of this script)",
    )
    args = parser.parse_args(argv)
    if not args.root.is_dir():
        parser.error(f"--root {args.root} is not a directory")
    problem = revision_problem(args.revision)
    if problem is not None:
        parser.error(f"--revision {args.revision} {problem}")
    if args.run_id <= 0:
        parser.error(f"--run-id {args.run_id} is not a workflow run ID")

    output = (
        args.output if args.output is not None else args.root.resolve() / DEFAULT_OUTPUT
    ).absolute()
    result = check_release_gate(
        args.root,
        args.evidence,
        run=args.run,
        jobs=args.jobs,
        artifacts=args.artifacts,
        revision=args.revision,
        run_id=args.run_id,
        output=output,
        oracles=load_oracles(),
        git=args.git,
    )

    print(f"Candidate checkout: {args.root.resolve()}")
    print(f"Candidate revision: {args.revision}")
    print(f"Release workflow run: {args.run_id}")
    if result.pins is not None:
        print("Pinned repositories:")
        for directory, identity, revision in result.pins:
            print(f"  {directory} ({identity}): {revision}")
    print(f"Required jobs: {', '.join(required_jobs())}")
    print(f"Required artifacts: {', '.join(required_artifacts())}")
    for diagnostic in result.diagnostics:
        print(f"error: {diagnostic}", file=sys.stderr)
    if result.diagnostics:
        print(
            f"The candidate did not pass the release gate: "
            f"{len(result.diagnostics)} problem(s) found. No snapshot was "
            "written, and no checkout was changed.",
            file=sys.stderr,
        )
        return 1

    for scenario, snapshot in result.snapshots:
        path = output / snapshot_name(scenario)
        try:
            write_report(path, snapshot)
        except OSError as error:
            print(
                f"error: {path}: the snapshot cannot be written: "
                f"{error.strerror or error}",
                file=sys.stderr,
            )
            return 1
        print(f"Snapshot of the Full integration run with the {scenario} smoke: {path}")
    print("The candidate passed the release gate.")
    return 0


def load_oracles() -> Oracles:
    """Return the independent report oracles of tests/support.py.

    The module is loaded from its file under its own name, so no other
    module named ``tests`` on the import path can stand in for it.
    """
    spec = importlib.util.spec_from_file_location("_release_gate_oracles", ORACLES)
    if spec is None or spec.loader is None:
        raise ImportError(f"{ORACLES} cannot be loaded")
    module = importlib.util.module_from_spec(spec)
    # Dataclasses in the module look it up while it runs.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return Oracles(
        provenance=module.report_violations,
        smoke=module.smoke_report_violations,
        full=module.full_report_violations,
    )


if __name__ == "__main__":
    sys.exit(main())
