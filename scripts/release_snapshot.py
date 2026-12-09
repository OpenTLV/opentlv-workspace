# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Generate or verify the release snapshot of a Workspace candidate.

The snapshot binds the candidate commit of the host checkout to the
reviewed pins of its integration.toml and to passed Full integration
evidence of that commit, as described in the "Release snapshot" section of
docs/integration.md:

- generate: check the candidate checkout and each aggregated Full
  integration report, and write the snapshot only if all of them agree.
- verify: check that a snapshot is exactly the one that generate writes
  for the candidate checkout and the same evidence.

Both commands only read the candidate checkout and the evidence. generate
writes only the snapshot, by default build/release/snapshot.json in the
host checkout, and writes nothing if a check fails. It refuses an output
in the candidate checkout that Git does not ignore, such as a tracked
file, and an output that is one of the evidence files.

Exit status: 0 if the snapshot was written or verified, 1 if a check
failed or the snapshot cannot be read or written, and 2 for a usage error.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from opentlv_workspace.manifest import revision_problem
from opentlv_workspace.provenance import write_report
from opentlv_workspace.snapshot import (
    SNAPSHOT_PATH,
    SnapshotResult,
    generate_snapshot,
    verify_snapshot,
)

DEFAULT_ROOT = Path(__file__).resolve().parent.parent


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Generate or verify the release snapshot that binds a Workspace "
            "candidate commit to its pins and its Full integration evidence. "
            "No checkout is changed."
        )
    )
    commands = parser.add_subparsers(dest="command", required=True)
    generate = commands.add_parser(
        "generate", help="check the candidate and its evidence and write a snapshot"
    )
    generate.add_argument(
        "--output",
        type=Path,
        metavar="PATH",
        help=(
            "where to write the snapshot, replacing an existing file "
            f"(default: {SNAPSHOT_PATH.as_posix()} in the host checkout)"
        ),
    )
    verify = commands.add_parser(
        "verify", help="check a snapshot against the candidate and its evidence"
    )
    verify.add_argument("snapshot", type=Path, help="the snapshot to verify")
    for command in (generate, verify):
        command.add_argument(
            "--evidence",
            type=Path,
            action="append",
            required=True,
            metavar="PATH",
            help=(
                "an aggregated Full integration report, full-integration.json; "
                "repeat for each platform"
            ),
        )
        command.add_argument(
            "--revision",
            metavar="SHA",
            help="the full commit SHA that the candidate checkout must be at",
        )
        command.add_argument(
            "--git",
            type=Path,
            metavar="PATH",
            help=(
                "Git executable to use (default: search the absolute PATH directories)"
            ),
        )
        command.add_argument(
            "--root",
            type=Path,
            default=DEFAULT_ROOT,
            help="candidate checkout (default: the checkout of this script)",
        )
    args = parser.parse_args(argv)
    if not args.root.is_dir():
        parser.error(f"--root {args.root} is not a directory")
    if args.revision is not None:
        problem = revision_problem(args.revision)
        if problem is not None:
            parser.error(f"--revision {args.revision} {problem}")

    options = {"revision": args.revision, "git": args.git}
    if args.command == "generate":
        output = (
            args.output
            if args.output is not None
            else args.root.resolve() / SNAPSHOT_PATH
        ).absolute()
        result = generate_snapshot(args.root, args.evidence, output=output, **options)
        _print_result(args.root, result)
        for diagnostic in result.diagnostics:
            print(f"error: {diagnostic}", file=sys.stderr)
        if result.snapshot is None:
            print(
                f"No snapshot was written: {len(result.diagnostics)} problem(s) "
                "found. No checkout was changed.",
                file=sys.stderr,
            )
            return 1
        try:
            write_report(output, result.snapshot)
        except OSError as error:
            print(
                f"error: {output}: the snapshot cannot be written: "
                f"{error.strerror or error}",
                file=sys.stderr,
            )
            return 1
        print(f"Snapshot: {output}")
        return 0

    result, problems = verify_snapshot(
        args.snapshot, args.root, args.evidence, **options
    )
    _print_result(args.root, result)
    print(f"Snapshot: {args.snapshot.absolute()}")
    for diagnostic in (*result.diagnostics, *problems):
        print(f"error: {diagnostic}", file=sys.stderr)
    if result.diagnostics or problems:
        print(
            f"The snapshot is not verified: "
            f"{len(result.diagnostics) + len(problems)} problem(s) found.",
            file=sys.stderr,
        )
        return 1
    print("The snapshot is verified.")
    return 0


def _print_result(root: Path, result: SnapshotResult) -> None:
    print(f"Candidate checkout: {root.resolve()}")
    print(f"Candidate revision: {result.revision or 'not recorded'}")
    if result.pins is not None:
        print("Pinned repositories:")
        for directory, identity, revision in result.pins:
            print(f"  {directory} ({identity}): {revision}")
    for item in result.evidence:
        platform = item.report["platform"]
        print(
            f"Evidence: {item.path} ({platform['system'] or 'unknown'}, "
            f"{platform['machine'] or 'unknown'}), sha256 {item.digest}"
        )


if __name__ == "__main__":
    sys.exit(main())
