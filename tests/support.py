# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Helpers that build inventories and host checkouts in temporary directories."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path

from opentlv_workspace.git import REPOSITORY_ENVIRONMENT

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent

# The installed Git, for tests that need a real executable. Tests that use it
# are skipped when Git is not installed.
_WHICH_GIT = shutil.which("git")
SYSTEM_GIT = Path(_WHICH_GIT).absolute() if _WHICH_GIT else None

VALID_ENTRIES: tuple[Mapping[str, str], ...] = (
    {
        "host": "github.com",
        "owner": "OpenTLV",
        "name": ".github",
        "directory": ".github",
    },
    {
        "host": "github.com",
        "owner": "OpenTLV",
        "name": "opentlv",
        "directory": "opentlv",
    },
)


def entry(**overrides: object) -> dict[str, object]:
    """Return a valid entry with selected fields replaced."""
    value: dict[str, object] = {
        "host": "github.com",
        "owner": "OpenTLV",
        "name": "example",
        "directory": "example",
    }
    value.update(overrides)
    return value


def inventory_text(entries: Iterable[Mapping[str, str]], *, version: int = 1) -> str:
    """Render an inventory with string fields in the documented layout."""
    lines = [f"version = {version}"]
    for item in entries:
        lines.extend(["", "[[repositories]]"])
        lines.extend(f"{key} = {json.dumps(value)}" for key, value in item.items())
    return "\n".join(lines) + "\n"


def workspace_text(entries: Iterable[Mapping[str, str]]) -> str:
    """Render the editor workspace that matches ``entries``."""
    folders = [{"name": "opentlv-workspace", "path": "."}]
    for item in entries:
        directory = item["directory"]
        folders.append({"name": directory, "path": f"../{directory}"})
    return json.dumps({"folders": folders}, indent=2) + "\n"


def write_text(path: Path, text: str) -> None:
    """Write UTF-8 text with LF line endings on every platform."""
    path.write_text(text, encoding="utf-8", newline="\n")


def make_executable(path: Path) -> Path:
    """Create an empty file at ``path`` that the owner may execute."""
    path.write_bytes(b"")
    path.chmod(0o755)
    return path


def tree(directory: Path) -> list[str]:
    """List every path under ``directory``, relative and sorted."""
    return sorted(
        item.relative_to(directory).as_posix() for item in directory.rglob("*")
    )


def snapshot(directory: Path) -> dict[str, bytes | None]:
    """Map every path under ``directory`` to its file content.

    Directories map to ``None``. Symbolic links are not followed, so a
    snapshot taken before and after a run shows any file that was created,
    removed, or changed, including inside ``.git``.
    """
    result: dict[str, bytes | None] = {}
    for root, directories, files in os.walk(directory):
        for name in directories:
            result[Path(root, name).relative_to(directory).as_posix()] = None
        for name in files:
            path = Path(root, name)
            key = path.relative_to(directory).as_posix()
            result[key] = None if path.is_symlink() else path.read_bytes()
    return result


def hermetic_git_environment(directory: Path) -> dict[str, str]:
    """Return variables that keep Git from reading user and system config.

    ``directory`` receives an empty global configuration file. Use the
    result with ``mock.patch.dict(os.environ, ...)``, so that fixture
    commands and the code under test see the same configuration.
    """
    config = directory / "gitconfig"
    config.write_bytes(b"")
    return {
        "GIT_CONFIG_GLOBAL": str(config),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
    }


def run_git(*args: str, cwd: Path) -> str:
    """Run the installed Git in ``cwd`` and return its standard output.

    The variables in ``REPOSITORY_ENVIRONMENT`` are removed, as the code
    under test removes them. A Git hook that runs the tests, such as the
    pre-commit hook, receives ``GIT_INDEX_FILE`` and others, which would
    otherwise make fixture commands use the index of another repository.
    """
    assert SYSTEM_GIT is not None, "Git is not installed"
    environment = {
        key: value
        for key, value in os.environ.items()
        if key.upper() not in REPOSITORY_ENVIRONMENT
    }
    completed = subprocess.run(
        [str(SYSTEM_GIT), *args],
        cwd=cwd,
        env=environment,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    if completed.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {completed.stderr}")
    return completed.stdout


def make_checkout(
    path: Path, *, origin: str | None = None, commit: bool = True
) -> Path:
    """Create a local Git checkout at ``path``, without network access.

    With ``commit``, the checkout has one commit on ``main`` that tracks
    ``README.md``. With ``origin``, the remote ``origin`` is set to that URL.
    """
    path.mkdir(parents=True, exist_ok=True)
    run_git("init", "--quiet", "--initial-branch=main", cwd=path)
    if commit:
        write_text(path / "README.md", "fixture\n")
        run_git("add", "README.md", cwd=path)
        run_git(
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "--quiet",
            "--message=Add fixture",
            cwd=path,
        )
    if origin is not None:
        run_git("remote", "add", "origin", origin, cwd=path)
    return path


# Serves "git@<host>:<path>" from bare repositories under a local directory,
# so SSH remotes clone without network access. Git runs it as
# <command> <host> "git-upload-pack '<path>'".
FAKE_SSH = """import shlex
import subprocess
import sys
from pathlib import Path

git, root = sys.argv[1], Path(sys.argv[2])
program, path = shlex.split(sys.argv[-1])
service = program.removeprefix("git-")
sys.exit(subprocess.run([git, service, str(root / path)]).returncode)
"""


def fake_ssh_environment(directory: Path, remotes: Path) -> dict[str, str]:
    """Return variables that serve SSH remotes from bare repositories.

    ``directory`` receives the fake SSH command. A remote
    ``git@<host>:<owner>/<name>.git`` is served from
    ``<remotes>/<owner>/<name>.git``, as :func:`make_remote` creates it, so
    clones need no network access.
    """
    assert SYSTEM_GIT is not None, "Git is not installed"
    script = directory / "fake_ssh.py"
    write_text(script, FAKE_SSH)
    command = " ".join(
        f'"{Path(item).as_posix()}"'
        for item in (sys.executable, script, SYSTEM_GIT, remotes)
    )
    return {"GIT_SSH_COMMAND": command, "GIT_SSH_VARIANT": "simple"}


def make_remote(remotes: Path, owner: str, name: str) -> Path:
    """Create the bare repository ``<remotes>/<owner>/<name>.git``.

    It holds the single commit of :func:`make_checkout`, whose source
    checkout is created under ``<remotes>/../sources``.
    """
    source = make_checkout(remotes.parent / "sources" / owner / name)
    bare = remotes / owner / f"{name}.git"
    bare.parent.mkdir(parents=True, exist_ok=True)
    run_git("clone", "--quiet", "--bare", str(source), str(bare), cwd=remotes.parent)
    return bare


def copy_scripts(root: Path) -> Path:
    """Copy the workspace scripts into the host checkout ``root``."""
    shutil.copytree(
        REPOSITORY_ROOT / "scripts",
        root / "scripts",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    return root / "scripts"


def make_host(
    parent: Path,
    *,
    name: str = "opentlv-workspace",
    inventory: str | None = None,
    workspace: str | None = None,
) -> Path:
    """Create a host checkout with an inventory and an editor workspace."""
    root = parent / name
    root.mkdir(parents=True)
    if inventory is None:
        inventory = inventory_text(VALID_ENTRIES)
    if workspace is None:
        workspace = workspace_text(VALID_ENTRIES)
    write_text(root / "repositories.toml", inventory)
    write_text(root / "opentlv.code-workspace", workspace)
    return root
