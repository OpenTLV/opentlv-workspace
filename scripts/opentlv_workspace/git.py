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
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

VERSION_TIMEOUT_SECONDS = 30
QUERY_TIMEOUT_SECONDS = 30
INSTALL_HINT = (
    "install Git from https://git-scm.com/ and add it to PATH, "
    "or pass its location with --git"
)

# Some builds append a description, as in "git version 2.39.3 (Apple Git-145)".
_VERSION = re.compile(r"git version (\d+\.\d+\S*)(?: .*)?")

# Environment variables that make Git use a repository, work tree, or object
# store other than the one found from the directory passed with -C, or that
# change how far Git searches for it. They are removed for queries, so the
# answer describes the directory itself, and for clones, so the new
# repository is created at the requested path.
REPOSITORY_ENVIRONMENT = frozenset(
    {
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_CEILING_DIRECTORIES",
        "GIT_COMMON_DIR",
        "GIT_DIR",
        "GIT_DISCOVERY_ACROSS_FILESYSTEM",
        "GIT_INDEX_FILE",
        "GIT_NAMESPACE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_PREFIX",
        "GIT_WORK_TREE",
    }
)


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
    name = executable_name()
    found = search_executable(name, search_path)
    if found is None:
        raise GitError(
            f"{name} not found in the absolute PATH directories; {INSTALL_HINT}"
        )
    return found


def search_executable(name: str, search_path: str | None = None) -> Path | None:
    """Return the first executable file ``name`` in ``search_path``, or ``None``.

    ``search_path`` defaults to the ``PATH`` environment variable. Relative
    entries, including empty ones, are skipped, and on Windows surrounding
    double quotes are removed from an entry, as Windows does.
    """
    if search_path is None:
        search_path = os.environ.get("PATH", os.defpath)
    for entry in search_path.split(os.pathsep):
        directory = entry.strip('"') if sys.platform == "win32" else entry
        if not directory or not os.path.isabs(directory):
            continue
        candidate = Path(directory, name)
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    return None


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
        detail = first_line(completed.stderr) or first_line(completed.stdout)
        suffix = f": {detail}" if detail else ""
        raise GitError(
            f"{executable} --version failed with exit status "
            f"{completed.returncode}{suffix}"
        )
    version = parse_version(completed.stdout)
    if version is None:
        output = first_line(completed.stdout) or "no output"
        raise GitError(
            f"{executable} does not look like Git; --version printed {output!r}"
        )
    return version


def query_git(
    executable: Path,
    directory: Path,
    *args: str,
    options: Sequence[str] = (),
) -> subprocess.CompletedProcess[str]:
    """Run a read-only Git command in ``directory`` and return the result.

    The command runs as ``git -C <directory> <options> <args>`` from an
    argument vector, without a shell, with no input, and with the variables
    in :data:`REPOSITORY_ENVIRONMENT` removed. ``options`` are global Git
    options, such as ``--no-optional-locks``, and ``args`` start with the
    subcommand. A non-zero exit status is returned, not raised.
    :class:`GitError` is raised only if Git cannot be started or does not
    finish within :data:`QUERY_TIMEOUT_SECONDS`.
    """
    command = [str(executable), "-C", str(directory), *options, *args]
    return _run(command, args[0] if args else "", timeout=QUERY_TIMEOUT_SECONDS)


def clone_git(
    executable: Path, url: str, destination: Path
) -> subprocess.CompletedProcess[str]:
    """Clone ``url`` into the absolute path ``destination`` and return the result.

    The command runs as ``git clone --quiet --origin origin -- <url>
    <destination>`` from an argument vector, without a shell, with no input,
    from the parent directory of ``destination``, and with the variables in
    :data:`REPOSITORY_ENVIRONMENT` removed. ``--`` keeps the URL and the
    destination from being read as options, and ``--origin`` names the
    remote ``origin`` whatever ``clone.defaultRemoteName`` says. Git refuses
    to clone into a path that exists and is not an empty directory, so an
    existing file or checkout is never overwritten.

    There is no time limit, because a clone can take long and Git may ask
    for credentials on the terminal. A non-zero exit status is returned, not
    raised. :class:`GitError` is raised only if Git cannot be started.
    """
    if not destination.is_absolute():
        raise ValueError(f"the clone destination {destination} is not absolute")
    command = [
        str(executable),
        "clone",
        "--quiet",
        "--origin",
        "origin",
        "--",
        url,
        str(destination),
    ]
    return _run(command, "clone", cwd=destination.parent)


def run_bounded(
    executable: Path, directory: Path, *args: str, timeout: float
) -> subprocess.CompletedProcess[str]:
    """Run a Git command in ``directory`` that must finish within ``timeout``.

    The command runs as ``git -C <directory> <args>`` from an argument
    vector, without a shell, with no input, with the variables in
    :data:`REPOSITORY_ENVIRONMENT` removed, and with ``GIT_TERMINAL_PROMPT``
    set to ``0``, so Git fails instead of asking for credentials. Unlike
    :func:`query_git`, the command may change the repository, so use it
    only for repositories that the caller created. A non-zero exit status
    is returned, not raised. :class:`GitError` is raised if Git cannot be
    started or does not finish within ``timeout`` seconds.
    """
    command = [str(executable), "-C", str(directory), *args]
    return _run(
        command,
        args[0] if args else "",
        timeout=timeout,
        extra={"GIT_TERMINAL_PROMPT": "0"},
    )


def _run(
    command: list[str],
    name: str,
    *,
    timeout: float | None = None,
    cwd: Path | None = None,
    extra: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    environment = {
        key: value
        for key, value in os.environ.items()
        if key.upper() not in REPOSITORY_ENVIRONMENT
    }
    if extra is not None:
        environment.update(extra)
    try:
        return subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            env=environment,
            cwd=cwd,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise GitError(f"git {name} did not finish within {timeout} seconds") from None
    except OSError as error:
        raise GitError(f"cannot run {command[0]}: {error.strerror or error}") from None


def parse_version(output: str) -> str | None:
    """Return the version from ``git --version`` output, or ``None``.

    Platform suffixes are kept, as in ``2.47.1.windows.1``, and a trailing
    description is dropped.
    """
    match = _VERSION.fullmatch(first_line(output))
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


def first_line(text: str) -> str:
    """Return the first line of ``text`` without surrounding white space."""
    lines = text.strip().splitlines()
    return lines[0].strip() if lines else ""
