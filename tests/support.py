# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Helpers that build inventories and host checkouts in temporary directories."""

from __future__ import annotations

import json
import os
import re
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


# The provenance report format of docs/integration.md, written out here
# instead of imported, so that a change to the code that the document does
# not describe fails the tests.
REPORT_KEYS = (
    "schema",
    "schema_version",
    "status",
    "scenario",
    "workspace",
    "repositories",
    "problems",
)
REPORT_SCHEMA = "opentlv-integration-provenance"
REPORT_SCHEMA_VERSION = 1
WORKSPACE_KEYS = ("revision", "status", "checks", "problem")
WORKSPACE_CHECKS = ("checkout", "revision", "hidden-changes", "clean-work-tree")
REPOSITORY_KEYS = ("directory", "expected", "actual", "status", "checks", "problem")
REPOSITORY_CHECKS = (
    "checkout",
    "origin",
    "revision",
    "hidden-changes",
    "clean-work-tree",
)
IDENTITY_KEYS = ("repository", "revision")
PROBLEM_KEYS = ("source", "location", "message")
HOST_CHECKOUT_SOURCE = "host checkout"
_SHA = re.compile(r"[0-9a-f]{40}")
# The checks stop at the first failure: passed checks, then at most one
# failed check, then checks that did not run.
_OUTCOMES = re.compile(r"P*F?N*")
_OUTCOME_CODES = {"passed": "P", "failed": "F", "not-run": "N"}


def report_violations(report: object) -> list[str]:
    """Return how ``report`` breaks the documented provenance report format.

    The report is the parsed JSON of ``scripts/check_integration.py``. Each
    violation names the key and the rule, and an empty list means that the
    report follows the "Report format" section of docs/integration.md:
    the keys and their order, the values, the order of the checks, and the
    agreement between the status of the run, the status of each entry, its
    checks, and the problems. The test still checks what the report says.
    """
    found: list[str] = []
    if not _has_keys(found, "report", report, REPORT_KEYS):
        return found
    assert isinstance(report, dict)
    if report["schema"] != REPORT_SCHEMA:
        found.append(f"schema: {report['schema']!r} is not {REPORT_SCHEMA!r}")
    version = report["schema_version"]
    if type(version) is not int or version != REPORT_SCHEMA_VERSION:
        found.append(f"schema_version: {version!r} is not {REPORT_SCHEMA_VERSION}")
    if report["status"] not in ("passed", "failed"):
        found.append(f"status: {report['status']!r} is not passed or failed")
    if report["scenario"] not in ("sibling", "remote"):
        found.append(f"scenario: {report['scenario']!r} is not sibling or remote")

    problems = report["problems"]
    messages: list[tuple[object, object]] = []
    if not isinstance(problems, list):
        found.append("problems: is not a list")
        problems = []
    for index, problem in enumerate(problems):
        name = f"problems[{index}]"
        if not _has_keys(found, name, problem, PROBLEM_KEYS):
            continue
        if not _is_text(problem["source"]):
            found.append(f"{name}.source: is not a non-empty string")
        if problem["location"] is not None and not _is_text(problem["location"]):
            found.append(f"{name}.location: is not null or a non-empty string")
        if not _is_text(problem["message"]):
            found.append(f"{name}.message: is not a non-empty string")
        messages.append((problem["source"], problem["message"]))

    workspace = report["workspace"]
    workspace_verified = False
    if _has_keys(found, "workspace", workspace, WORKSPACE_KEYS):
        workspace_verified = workspace["status"] == "verified"
        _check_evidence(found, "workspace", workspace, WORKSPACE_CHECKS)
        revision = workspace["revision"]
        if revision is not None and not _is_sha(revision):
            found.append(f"workspace.revision: {revision!r} is not a full SHA")
        if workspace_verified and revision is None:
            found.append("workspace.revision: is null, but the workspace is verified")
        if workspace["status"] == "not-checked" and revision is not None:
            found.append("workspace.revision: is set, but no check ran")
        _check_listed(
            found, "workspace", (HOST_CHECKOUT_SOURCE, workspace["problem"]), messages
        )

    entries = report["repositories"]
    all_verified = False
    if not isinstance(entries, list):
        found.append("repositories: is not a list")
    else:
        all_verified = bool(entries)
        directories: set[object] = set()
        for index, item in enumerate(entries):
            name = f"repositories[{index}]"
            if not _has_keys(found, name, item, REPOSITORY_KEYS):
                all_verified = False
                continue
            all_verified = all_verified and item["status"] == "verified"
            directory = item["directory"]
            if not _is_text(directory):
                found.append(f"{name}.directory: is not a non-empty string")
            elif directory in directories:
                found.append(f"{name}.directory: {directory!r} is listed twice")
            directories.add(directory)
            _check_repository(found, name, item)
            if isinstance(item["expected"], dict):
                source = item["expected"].get("repository")
                _check_listed(found, name, (source, item["problem"]), messages)

    should_pass = workspace_verified and all_verified and not problems
    if report["status"] == "passed" and not should_pass:
        found.append(
            "status: is passed, but not every check passed or a problem is listed"
        )
    if report["status"] == "failed" and should_pass:
        found.append("status: is failed, but every check passed")
    if report["status"] == "failed" and not problems:
        found.append("problems: is empty, but the run failed")
    return found


def _has_keys(
    found: list[str], name: str, value: object, keys: tuple[str, ...]
) -> bool:
    if not isinstance(value, dict):
        found.append(f"{name}: is not an object")
        return False
    if tuple(value) != keys:
        found.append(f"{name}: has keys {list(value)}, not {list(keys)}")
        return False
    return True


def _is_text(value: object) -> bool:
    return isinstance(value, str) and bool(value)


def _is_sha(value: object) -> bool:
    return isinstance(value, str) and _SHA.fullmatch(value) is not None


def _check_evidence(
    found: list[str], name: str, value: dict[str, object], checks: tuple[str, ...]
) -> None:
    """Check the status, checks, and problem of the workspace or an entry."""
    status = value["status"]
    if status not in ("verified", "failed", "not-checked"):
        found.append(f"{name}.status: {status!r} is not a documented status")
        return
    outcomes = value["checks"]
    if not _has_keys(found, f"{name}.checks", outcomes, checks):
        return
    assert isinstance(outcomes, dict)
    if any(item not in _OUTCOME_CODES for item in outcomes.values()):
        found.append(f"{name}.checks: has an outcome that is not documented")
        return
    codes = "".join(_OUTCOME_CODES[item] for item in outcomes.values())
    if _OUTCOMES.fullmatch(codes) is None:
        found.append(f"{name}.checks: a check ran after a failed check")
    problem = value["problem"]
    if problem is not None and not _is_text(problem):
        found.append(f"{name}.problem: is not null or a non-empty string")
    if status == "verified" and (set(codes) != {"P"} or problem is not None):
        found.append(f"{name}: is verified, but a check did not pass")
    if status == "failed" and problem is None:
        found.append(f"{name}: failed without a problem")
    if status == "failed" and "P" in codes and "F" not in codes:
        # A failure either fails a check or happens before any check runs.
        found.append(f"{name}: failed, but no check failed")
    if status == "not-checked" and (set(codes) - {"N"} or problem is not None):
        found.append(f"{name}: is not checked, but a check ran")


def _check_repository(found: list[str], name: str, item: dict[str, object]) -> None:
    _check_evidence(found, name, item, REPOSITORY_CHECKS)
    expected, actual = item["expected"], item["actual"]
    if _has_keys(found, f"{name}.expected", expected, IDENTITY_KEYS):
        assert isinstance(expected, dict)
        if not _is_text(expected["repository"]):
            found.append(f"{name}.expected.repository: is not a non-empty string")
        if not _is_sha(expected["revision"]):
            found.append(f"{name}.expected.revision: is not a full SHA")
    if _has_keys(found, f"{name}.actual", actual, IDENTITY_KEYS):
        assert isinstance(actual, dict)
        if actual["repository"] is not None and not _is_text(actual["repository"]):
            found.append(f"{name}.actual.repository: is not null or a string")
        if actual["revision"] is not None and not _is_sha(actual["revision"]):
            found.append(f"{name}.actual.revision: is not null or a full SHA")
        if item["status"] == "verified" and actual != expected:
            found.append(f"{name}: is verified, but actual differs from expected")
        if item["status"] == "not-checked" and actual != {
            "repository": None,
            "revision": None,
        }:
            found.append(f"{name}.actual: is recorded, but nothing was checked")


def _check_listed(
    found: list[str],
    name: str,
    problem: tuple[object, object],
    messages: list[tuple[object, object]],
) -> None:
    """Check that the problem of ``name`` is also listed under ``problems``."""
    if problem[1] is not None and problem not in messages:
        found.append(f"{name}.problem: is not listed under problems")
