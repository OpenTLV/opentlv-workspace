# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Run the offline workspace tests and check that only expected tests skip.

Prints the platform, the Python and Git versions, and whether symbolic links
can be created, then runs the suite as ``python -m unittest discover``
does. The run fails if Git is missing, if a test fails or errors, if no test
runs, or if a test is skipped for a reason that docs/testing.md does not
list for this platform. With ``--python``, it also fails unless the
interpreter is a final CPython release of that version.

Exit status: 0 if the suite passes, 1 if a check fails, and 2 for a usage
error.
"""

from __future__ import annotations

import argparse
import platform
import re
import sys
import tempfile
import unittest
from pathlib import Path

from opentlv_workspace.git import GitError, discover_git
from opentlv_workspace.skips import can_create_symlinks, unexpected_skips

DEFAULT_ROOT = Path(__file__).resolve().parent.parent
_VERSION = re.compile(r"3\.(\d+)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Run the workspace tests and fail on a skip that is not expected "
            "on this platform."
        )
    )
    parser.add_argument(
        "--python",
        metavar="3.X",
        help="fail unless this is a final CPython 3.X release",
    )
    parser.add_argument(
        "--start-directory",
        type=Path,
        default=DEFAULT_ROOT / "tests",
        help="directory to discover tests in (default: tests/ of this checkout)",
    )
    parser.add_argument(
        "--top-level-directory",
        type=Path,
        default=DEFAULT_ROOT,
        help="top-level directory of the test packages (default: this checkout)",
    )
    args = parser.parse_args(argv)
    if args.python is not None and not _VERSION.fullmatch(args.python):
        parser.error(f"--python {args.python} is not a version like 3.11")
    if not args.start_directory.is_dir():
        parser.error(f"--start-directory {args.start_directory} is not a directory")

    problem = _interpreter_problem(args.python)
    if problem is not None:
        print(f"error: {problem}", file=sys.stderr)
        return 1
    try:
        git = discover_git()
    except GitError as error:
        print(f"error: Git is required: {error}", file=sys.stderr)
        return 1
    with tempfile.TemporaryDirectory() as directory:
        symlinks = can_create_symlinks(Path(directory).resolve())

    print(f"Platform: {platform.platform()} ({sys.platform}, {platform.machine()})")
    print(f"Python: {platform.python_implementation()} {platform.python_version()}")
    print(f"Git: {git.version} ({git.executable})")
    print(f"Symbolic links: {'allowed' if symlinks else 'not allowed'}")
    sys.stdout.flush()

    suite = unittest.TestLoader().discover(
        str(args.start_directory.resolve()),
        top_level_dir=str(args.top_level_directory.resolve()),
    )
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    sys.stderr.flush()

    if not result.wasSuccessful():
        print("error: the workspace tests failed", file=sys.stderr)
        return 1
    if result.testsRun == 0:
        print("error: no tests were found", file=sys.stderr)
        return 1
    skipped = [(test.id(), reason) for test, reason in result.skipped]
    unexpected = unexpected_skips(skipped, symlinks=symlinks)
    for test, reason in unexpected:
        print(f"error: unexpected skip: {test}: {reason}", file=sys.stderr)
    if unexpected:
        print(
            f"{len(unexpected)} unexpected skip(s); see the expected skips "
            "in docs/testing.md.",
            file=sys.stderr,
        )
        return 1
    print(
        f"{result.testsRun} tests ran: "
        f"{result.testsRun - len(skipped)} passed, {len(skipped)} skipped as expected."
    )
    return 0


def _interpreter_problem(version: str | None) -> str | None:
    if version is None:
        return None
    actual = f"{platform.python_implementation()} {platform.python_version()}"
    if platform.python_implementation() != "CPython":
        return f"expected CPython {version}, but this is {actual}"
    if f"{sys.version_info.major}.{sys.version_info.minor}" != version:
        return f"expected CPython {version}, but this is {actual}"
    if sys.version_info.releaselevel != "final":
        return f"expected a final CPython {version} release, but this is {actual}"
    return None


if __name__ == "__main__":
    sys.exit(main())
