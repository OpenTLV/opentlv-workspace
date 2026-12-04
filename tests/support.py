# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Helpers that build inventories and host checkouts in temporary directories."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import unittest
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from unittest import mock

from opentlv_workspace.git import REPOSITORY_ENVIRONMENT

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent

# The installed Git, for tests that need a real executable. Tests that use it
# are skipped when Git is not installed.
_WHICH_GIT = shutil.which("git")
SYSTEM_GIT = Path(_WHICH_GIT).absolute() if _WHICH_GIT else None

# Fixture Git commands that do not finish in this time fail the test instead
# of hanging it, for example if a command waits for the network.
FIXTURE_TIMEOUT_SECONDS = 60

# Global configuration files created by hermetic_git_environment(). Fixture
# commands run only while one of them is the global configuration.
_HERMETIC_CONFIGS: set[str] = set()

# Content of those files. Git runs automatic maintenance after commands such
# as `git commit`, by default as a detached background process. It could
# create or remove files under `.git` after the command returns, so a later
# snapshot() would show changes that the code under test did not make.
_HERMETIC_CONFIG = b"[maintenance]\n\tauto = false\n[gc]\n\tauto = 0\n"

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


# Pins for VALID_ENTRIES, in the same order. The revisions are synthetic and
# name no real commit; validation does not look them up.
VALID_PINS: tuple[Mapping[str, str], ...] = (
    {
        "host": "github.com",
        "owner": "OpenTLV",
        "name": ".github",
        "revision": "1" * 40,
    },
    {
        "host": "github.com",
        "owner": "OpenTLV",
        "name": "opentlv",
        "revision": "2" * 40,
    },
)


def pin(**overrides: object) -> dict[str, object]:
    """Return a valid pin with selected fields replaced."""
    value: dict[str, object] = {
        "host": "github.com",
        "owner": "OpenTLV",
        "name": "example",
        "revision": "0123456789abcdef0123456789abcdef01234567",
    }
    value.update(overrides)
    return value


def pins_for(entries: Iterable[Mapping[str, str]]) -> list[dict[str, object]]:
    """Return one valid pin for each inventory entry, in the same order."""
    return [
        pin(host=item["host"], owner=item["owner"], name=item["name"])
        for item in entries
    ]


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


def manifest_text(pins: Iterable[Mapping[str, str]], *, version: int = 1) -> str:
    """Render an integration manifest with string fields in the documented layout."""
    return inventory_text(pins, version=version)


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

    ``directory`` receives a global configuration file that only disables
    automatic maintenance and garbage collection. Only local paths may be
    used as remotes, so Git refuses HTTPS, SSH, and Git
    protocol remotes instead of contacting a server. Prefer
    :func:`isolate_git`, which also removes the contributor's Git variables.
    """
    config = directory / "gitconfig"
    config.write_bytes(_HERMETIC_CONFIG)
    _HERMETIC_CONFIGS.add(str(config))
    return {
        "GIT_ALLOW_PROTOCOL": "file",
        "GIT_CONFIG_GLOBAL": str(config),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
    }


def isolate_git(
    test: unittest.TestCase, directory: Path, *, remotes: Path | None = None
) -> dict[str, str]:
    """Isolate Git from the contributor's setup until ``test`` ends.

    Every ``GIT_*`` variable is removed from ``os.environ``, including
    configuration passed through ``GIT_CONFIG_COUNT`` or
    ``GIT_CONFIG_PARAMETERS``, credential helpers such as ``GIT_ASKPASS``,
    and SSH commands, and the variables of :func:`hermetic_git_environment`
    are set instead. With ``remotes``, SSH remotes are served from the bare
    repositories under that directory, as :func:`fake_ssh_environment`
    describes. Fixture commands, the code under test, and scripts started
    with ``os.environ`` see the same configuration. The previous environment
    is restored when the test ends, also if it fails.

    Return the variables that were set.
    """
    environment = hermetic_git_environment(directory)
    if remotes is not None:
        environment.update(fake_ssh_environment(directory, remotes))
    patcher = mock.patch.dict(os.environ)
    patcher.start()
    test.addCleanup(patcher.stop)
    for key in [key for key in os.environ if _is_contributor_variable(key)]:
        del os.environ[key]
    os.environ.update(environment)
    return environment


def _is_contributor_variable(key: str) -> bool:
    name = key.upper()
    return name.startswith("GIT_") or name == "SSH_ASKPASS"


def run_git(*args: str, cwd: Path) -> str:
    """Run the installed Git in ``cwd`` and return its standard output.

    Fixture commands run only inside :func:`isolate_git`, so they never read
    the contributor's Git configuration, credentials, or hooks, and never
    contact a server. The variables in ``REPOSITORY_ENVIRONMENT`` are also
    removed, as the code under test removes them. A Git hook that runs the
    tests, such as the pre-commit hook, receives ``GIT_INDEX_FILE`` and
    others, which would otherwise make fixture commands use the index of
    another repository.
    """
    assert SYSTEM_GIT is not None, "Git is not installed"
    if not git_is_isolated():
        raise AssertionError(
            "fixture Git commands must run inside isolate_git(), so that they "
            "cannot read the contributor's configuration or contact a server"
        )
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
        timeout=FIXTURE_TIMEOUT_SECONDS,
        check=False,
    )
    if completed.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {completed.stderr}")
    return completed.stdout


def git_is_isolated() -> bool:
    """Return whether Git uses a configuration of :func:`hermetic_git_environment`."""
    return (
        os.environ.get("GIT_CONFIG_GLOBAL") in _HERMETIC_CONFIGS
        and os.environ.get("GIT_CONFIG_NOSYSTEM") == "1"
        and os.environ.get("GIT_ALLOW_PROTOCOL") in ("file", "file:ssh")
    )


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
    clones need no network access. SSH remotes are allowed in addition to
    local paths; HTTPS and Git protocol remotes stay refused.
    """
    assert SYSTEM_GIT is not None, "Git is not installed"
    script = directory / "fake_ssh.py"
    write_text(script, FAKE_SSH)
    command = " ".join(
        f'"{Path(item).as_posix()}"'
        for item in (sys.executable, script, SYSTEM_GIT, remotes)
    )
    return {
        "GIT_ALLOW_PROTOCOL": "file:ssh",
        "GIT_SSH_COMMAND": command,
        "GIT_SSH_VARIANT": "simple",
    }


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
    manifest: str | None = None,
) -> Path:
    """Create a host checkout with an inventory, editor workspace, and manifest."""
    root = parent / name
    root.mkdir(parents=True)
    if inventory is None:
        inventory = inventory_text(VALID_ENTRIES)
    if workspace is None:
        workspace = workspace_text(VALID_ENTRIES)
    if manifest is None:
        manifest = manifest_text(VALID_PINS)
    write_text(root / "repositories.toml", inventory)
    write_text(root / "opentlv.code-workspace", workspace)
    write_text(root / "integration.toml", manifest)
    return root


def commit_all(path: Path, message: str) -> str:
    """Commit every change in the checkout ``path`` and return the new SHA."""
    run_git("add", "--all", cwd=path)
    run_git(
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "--quiet",
        f"--message={message}",
        cwd=path,
    )
    return run_git("rev-parse", "HEAD", cwd=path).strip()


@dataclass(frozen=True)
class PinnedWorkspace:
    """A committed host checkout whose manifest pins fixture remotes.

    ``revisions`` maps each repository name of :data:`VALID_ENTRIES` to its
    pinned commit, which the bare repository under ``remotes`` serves.
    ``sources`` maps the names to the checkouts that the remotes were
    cloned from.
    """

    host: Path
    remotes: Path
    sources: dict[str, Path]
    revisions: dict[str, str]

    @property
    def parent(self) -> Path:
        return self.host.parent

    def make_siblings(self) -> dict[str, Path]:
        """Clone every pinned repository next to the host over SSH."""
        paths = {}
        for item in VALID_ENTRIES:
            path = self.parent / item["directory"]
            run_git(
                "clone",
                "--quiet",
                f"git@{item['host']}:{item['owner']}/{item['name']}.git",
                str(path),
                cwd=self.parent,
            )
            paths[item["name"]] = path
        return paths


def make_pinned_workspace(
    base: Path, *, name: str = "opentlv-workspace"
) -> PinnedWorkspace:
    """Create remotes for :data:`VALID_ENTRIES` and a host that pins them.

    The remotes are created under ``<base>/remotes`` and the host checkout
    at ``<base>/parent/<name>``, as one commit that ignores ``build/``. Call
    :func:`isolate_git` with ``remotes=<base>/remotes`` first, so that SSH
    remotes are served from the fixtures.
    """
    remotes = base / "remotes"
    sources: dict[str, Path] = {}
    revisions: dict[str, str] = {}
    for item in VALID_ENTRIES:
        bare = make_remote(remotes, item["owner"], item["name"])
        # Like GitHub, serve any commit reachable from a branch, also to
        # clients that use protocol version 0.
        run_git("config", "uploadpack.allowReachableSHA1InWant", "true", cwd=bare)
        source = base / "sources" / item["owner"] / item["name"]
        sources[item["name"]] = source
        revisions[item["name"]] = run_git("rev-parse", "HEAD", cwd=source).strip()
    pins = [
        {
            **{key: item[key] for key in ("host", "owner", "name")},
            "revision": revisions[item["name"]],
        }
        for item in VALID_ENTRIES
    ]
    host = make_host(base / "parent", name=name, manifest=manifest_text(pins))
    write_text(host / ".gitignore", "build/\n")
    run_git("init", "--quiet", "--initial-branch=main", cwd=host)
    commit_all(host, "Add fixture workspace")
    return PinnedWorkspace(host, remotes, sources, revisions)
