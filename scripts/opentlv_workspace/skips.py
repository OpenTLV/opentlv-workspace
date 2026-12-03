# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""The tests that the workspace suite may skip, and where.

Each workspace test that depends on the platform skips itself with a fixed
reason. :data:`EXPECTED_SKIPS` lists every such test, the platforms on which
it may be skipped, and its reason, as documented in docs/testing.md. A skip
that is not listed, including a skip because Git is missing, is unexpected.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

WINDOWS = frozenset({"win32"})
POSIX = frozenset({"linux", "darwin"})

# The reason of a symbolic link skip continues with the operating system error.
SYMLINK_REASON = "cannot create symbolic links: "

_GIT = "tests.opentlv_workspace.test_git.FindGitTest."
_CHECKOUTS = "tests.opentlv_workspace.test_checkouts.InspectCheckoutTest."


@dataclass(frozen=True)
class ExpectedSkip:
    """A test that may be skipped on ``platforms`` with ``reason``.

    ``test`` is the unittest test ID. With ``needs_symlinks``, the test may
    be skipped only where symbolic links cannot be created, and ``reason`` is
    the start of the skip reason.
    """

    test: str
    platforms: frozenset[str]
    reason: str
    needs_symlinks: bool = False

    def allows(self, test: str, reason: str, platform: str, symlinks: bool) -> bool:
        """Return whether this entry allows ``test`` to skip with ``reason``."""
        if test != self.test or platform not in self.platforms:
            return False
        if self.needs_symlinks:
            return not symlinks and reason.startswith(self.reason)
        return reason == self.reason


EXPECTED_SKIPS: tuple[ExpectedSkip, ...] = (
    ExpectedSkip(
        _CHECKOUTS + "test_junction", POSIX, "junctions exist only on Windows"
    ),
    ExpectedSkip(
        _GIT + "test_quoted_path_entry_on_windows",
        POSIX,
        "PATH quoting is Windows only",
    ),
    ExpectedSkip(
        _GIT + "test_quoted_path_entry_is_not_absolute_elsewhere",
        WINDOWS,
        "Windows strips quotes from PATH",
    ),
    ExpectedSkip(
        _GIT + "test_skips_file_without_execute_permission",
        WINDOWS,
        "Windows has no execute permission bit",
    ),
    ExpectedSkip(
        _GIT + "test_explicit_path_without_execute_permission",
        WINDOWS,
        "Windows has no execute permission bit",
    ),
    ExpectedSkip(
        _CHECKOUTS + "test_symbolic_link",
        WINDOWS,
        SYMLINK_REASON,
        needs_symlinks=True,
    ),
    ExpectedSkip(
        _CHECKOUTS + "test_dangling_symbolic_link",
        WINDOWS,
        SYMLINK_REASON,
        needs_symlinks=True,
    ),
)


def unexpected_skips(
    skipped: Iterable[tuple[str, str]],
    *,
    symlinks: bool,
    platform: str = sys.platform,
    expected: Iterable[ExpectedSkip] = EXPECTED_SKIPS,
) -> list[tuple[str, str]]:
    """Return the ``(test, reason)`` pairs of ``skipped`` that are not expected.

    ``symlinks`` tells whether the account may create symbolic links, and
    ``platform`` is a ``sys.platform`` value.
    """
    entries = tuple(expected)
    return [
        (test, reason)
        for test, reason in skipped
        if not any(item.allows(test, reason, platform, symlinks) for item in entries)
    ]


def can_create_symlinks(directory: Path) -> bool:
    """Return whether a directory symbolic link can be created in ``directory``.

    The probe link is removed again. On Windows, creating one needs the
    symbolic link privilege, which administrators and accounts on systems in
    Developer Mode have.
    """
    link = directory / "symlink-probe"
    try:
        os.symlink(directory, link, target_is_directory=True)
    except OSError:
        return False
    link.unlink()
    return True
