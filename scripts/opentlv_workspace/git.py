# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Find the Git executable and check that it runs.

Git is located either from an explicit path or by searching the absolute
directories on ``PATH``. Relative ``PATH`` entries, including empty ones,
are skipped, and the current directory is never searched implicitly, so the
result does not depend on where a command runs from.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

VERSION_TIMEOUT_SECONDS = 30
INSTALL_HINT = (
    "install Git from https://git-scm.com/ and add it to PATH, "
    "or pass its location with --git"
)

# Some builds append a description, as in "git version 2.39.3 (Apple Git-145)".
_VERSION = re.compile(r"git version (\d+\.\d+\S*)(?: .*)?")


@dataclass(frozen=True)
class Git:
    """A Git executable that runs and reports a version."""

    executable: Path
    version: str


class GitError(Exception):
    """Raised when Git cannot be found or does not run."""


def executable_name(platform: str = sys.platform) -> str:
    """Return the file name of the Git executable on ``platform``."""
    return "git.exe" if platform == "win32" else "git"


def discover_git(
    explicit: Path | None = None, *, search_path: str | None = None
) -> Git:
    """Find Git and return its location and version, or raise :class:`GitError`.

    ``explicit`` is a path given by the user; a relative path is resolved
    against the current directory. Without it, the directories in
    ``search_path`` are searched, which defaults to the ``PATH`` environment
    variable.
    """
    executable = find_git(explicit, search_path=search_path)
    return Git(executable, git_version(executable))


def find_git(explicit: Path | None = None, *, search_path: str | None = None) -> Path:
    """Return the absolute path of the Git executable; see :func:`discover_git`."""
    if explicit is not None:
        return _check_explicit(Path(os.path.abspath(explicit)))
    if search_path is None:
        search_path = os.environ.get("PATH", os.defpath)
    name = executable_name()
    for entry in search_path.split(os.pathsep):
        directory = entry.strip('"') if sys.platform == "win32" else entry
        if not directory or not os.path.isabs(directory):
            continue
        candidate = Path(directory, name)
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    raise GitError(f"{name} not found in the absolute PATH directories; {INSTALL_HINT}")


def git_version(executable: Path) -> str:
    """Run ``git --version`` and return the version, or raise :class:`GitError`."""
    try:
        completed = subprocess.run(
            [str(executable), "--version"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=VERSION_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise GitError(
            f"{executable} --version did not finish within "
            f"{VERSION_TIMEOUT_SECONDS} seconds"
        ) from None
    except OSError as error:
        raise GitError(f"cannot run {executable}: {error.strerror or error}") from None
    if completed.returncode != 0:
        detail = _first_line(completed.stderr) or _first_line(completed.stdout)
        suffix = f": {detail}" if detail else ""
        raise GitError(
            f"{executable} --version failed with exit status "
            f"{completed.returncode}{suffix}"
        )
    version = parse_version(completed.stdout)
    if version is None:
        output = _first_line(completed.stdout) or "no output"
        raise GitError(
            f"{executable} does not look like Git; --version printed {output!r}"
        )
    return version


def parse_version(output: str) -> str | None:
    """Return the version from ``git --version`` output, or ``None``.

    Platform suffixes are kept, as in ``2.47.1.windows.1``, and a trailing
    description is dropped.
    """
    match = _VERSION.fullmatch(_first_line(output))
    return None if match is None else match.group(1)


def _check_explicit(path: Path) -> Path:
    if path.is_dir():
        raise GitError(
            f"--git {path} is a directory; pass the path of the Git executable"
        )
    if not path.is_file():
        raise GitError(f"--git {path} does not exist; {INSTALL_HINT}")
    if not os.access(path, os.X_OK):
        raise GitError(f"--git {path} is not executable")
    return path


def _first_line(text: str) -> str:
    lines = text.strip().splitlines()
    return lines[0].strip() if lines else ""
