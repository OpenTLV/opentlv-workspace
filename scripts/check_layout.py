# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Validate the submodule layout and the editor workspace.

Checks .gitmodules and the Gitlinks against the rules in docs/layout.md and
checks that opentlv.code-workspace lists exactly the roots that the
submodules require. All three are read from the index, as the next commit
will record them, or from a commit with --revision, never from the work
tree. Submodules do not need to be initialized, and no network access is
used.

Exit status: 0 if the layout is valid, 1 if a problem is found, and 2 for a
usage error.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from opentlv_workspace.consistency import check_workspace
from opentlv_workspace.git import GitError, discover_git
from opentlv_workspace.submodules import revision_problem

DEFAULT_ROOT = Path(__file__).resolve().parent.parent


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Validate .gitmodules, the Gitlinks, and opentlv.code-workspace "
            "in a workspace checkout."
        )
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=DEFAULT_ROOT,
        help="workspace checkout to check (default: the checkout of this script)",
    )
    parser.add_argument(
        "--revision",
        help="full commit SHA to read the submodules from (default: the index)",
    )
    parser.add_argument(
        "--git", type=Path, help="Git executable (default: git on the PATH)"
    )
    args = parser.parse_args(argv)
    if not args.root.is_dir():
        parser.error(f"--root {args.root} is not a directory")
    if args.revision is not None:
        problem = revision_problem(args.revision)
        if problem is not None:
            parser.error(f"--revision {args.revision!r} {problem}")

    try:
        git = discover_git(args.git)
    except GitError as error:
        print(f"error: git: {error}", file=sys.stderr)
        return 1
    diagnostics = check_workspace(args.root, git.executable, revision=args.revision)
    for diagnostic in diagnostics:
        print(f"error: {diagnostic}", file=sys.stderr)
    if diagnostics:
        print(
            f"{len(diagnostics)} problem(s) found; see docs/layout.md for the rules.",
            file=sys.stderr,
        )
        return 1
    print("Submodules, Gitlinks, and editor workspace are consistent.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
