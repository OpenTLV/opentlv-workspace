# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Helpers that build submodule layouts and host checkouts in temporary directories."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import unittest
from collections.abc import Iterable, Mapping, Sequence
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


# Gitlink revisions for VALID_ENTRIES, in the same order. They are synthetic
# and name no real commit; validation does not look them up.
VALID_REVISIONS: tuple[str, ...] = ("1" * 40, "2" * 40)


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


def submodule_path(item: Mapping[str, str]) -> str:
    """Return the submodule path of ``item``, such as ``repos/opentlv``."""
    return f"repos/{item['directory']}"


def gitmodules_text(entries: Iterable[Mapping[str, str]]) -> str:
    """Render the ``.gitmodules`` that declares ``entries`` as documented."""
    lines: list[str] = []
    for item in entries:
        path = submodule_path(item)
        url = f"https://{item['host']}/{item['owner']}/{item['name']}.git"
        lines.extend(
            [
                f'[submodule "{path}"]',
                f"\tpath = {path}",
                f"\turl = {url}",
                "\tignore = all",
            ]
        )
    return "\n".join(lines) + "\n"


def workspace_text(entries: Iterable[Mapping[str, str]]) -> str:
    """Render the editor workspace that matches ``entries``."""
    folders = [{"name": "opentlv-workspace", "path": "."}]
    for item in entries:
        folders.append({"name": item["directory"], "path": submodule_path(item)})
    folders.sort(key=lambda folder: folder["name"].casefold())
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
    entries: Sequence[Mapping[str, str]] = VALID_ENTRIES,
    revisions: Sequence[str] = VALID_REVISIONS,
    gitmodules: str | None = None,
    workspace: str | None = None,
    gitlinks: Mapping[str, str] | None = None,
) -> Path:
    """Create a host checkout with ``.gitmodules``, Gitlinks, and an editor workspace.

    The host is a new Git repository whose index holds ``.gitmodules``, the
    editor workspace, and one Gitlink per entry at the revision in the same
    position of ``revisions``. ``gitlinks`` maps paths to commits and
    replaces those Gitlinks. Nothing is committed and no submodule is
    initialized. Call :func:`isolate_git` first.
    """
    root = parent / name
    root.mkdir(parents=True)
    run_git("init", "--quiet", "--initial-branch=main", cwd=root)
    if gitmodules is None:
        gitmodules = gitmodules_text(entries)
    if workspace is None:
        workspace = workspace_text(entries)
    write_text(root / ".gitmodules", gitmodules)
    write_text(root / "opentlv.code-workspace", workspace)
    run_git("add", ".gitmodules", "opentlv.code-workspace", cwd=root)
    if gitlinks is None:
        gitlinks = {
            submodule_path(item): revision
            for item, revision in zip(entries, revisions, strict=False)
        }
    set_gitlinks(root, gitlinks)
    return root


def set_gitlinks(root: Path, gitlinks: Mapping[str, str]) -> None:
    """Stage each path of ``gitlinks`` as a Gitlink to its commit in ``root``.

    Each path gets an empty directory, as Git leaves an uninitialized
    submodule, so that ``git add --all`` keeps the Gitlink.
    """
    for path, revision in gitlinks.items():
        (root / path).mkdir(parents=True, exist_ok=True)
        run_git(
            "update-index",
            "--add",
            "--cacheinfo",
            f"160000,{revision},{path}",
            cwd=root,
        )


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


def break_submodules(root: Path) -> None:
    """Commit a ``.gitmodules`` in ``root`` that the layout check rejects.

    Its entries set ``ignore = dirty`` instead of ``ignore = all``, so no
    pin can be resolved from the commit.
    """
    gitmodules = root / ".gitmodules"
    text = gitmodules.read_text(encoding="utf-8")
    write_text(gitmodules, text.replace("ignore = all", "ignore = dirty"))
    commit_all(root, "Change the ignore setting")


@dataclass(frozen=True)
class PinnedWorkspace:
    """A committed host checkout whose Gitlinks pin fixture remotes.

    ``revisions`` maps each repository name to its pinned commit, which the
    bare repository under ``remotes`` serves. ``sources`` maps the names to
    the checkouts that the remotes were cloned from. The submodules are not
    initialized until :meth:`init_submodules` runs.
    """

    host: Path
    remotes: Path
    sources: dict[str, Path]
    revisions: dict[str, str]
    entries: Sequence[Mapping[str, str]]

    @property
    def parent(self) -> Path:
        return self.host.parent

    @property
    def repos(self) -> Path:
        """The directory of the submodule checkouts in the host."""
        return self.host / "repos"

    def pin(self, revisions: Mapping[str, str]) -> None:
        """Commit Gitlinks changed to ``revisions`` in the host.

        ``revisions`` maps repository names to the commits to pin; the other
        repositories keep their fixture commits. Initialized submodule
        checkouts are not changed.
        """
        by_name = {item["name"]: item for item in self.entries}
        set_gitlinks(
            self.host,
            {submodule_path(by_name[name]): value for name, value in revisions.items()},
        )
        commit_all(self.host, "Change the pins")

    def init_submodules(self, *names: str) -> dict[str, Path]:
        """Initialize submodules at their Gitlinks, as a contributor does.

        Only the repositories in ``names`` are initialized, or every one
        without ``names``; the others keep the empty directory that Git
        leaves for an uninitialized submodule. The canonical HTTPS URLs
        reach the fixture remotes over SSH through an ``insteadOf`` rewrite,
        as a contributor who uses SSH sets it up. The rewrite applies to
        this command only, so HTTPS stays unserved. Return the checkout
        path of every repository, initialized or not.
        """
        paths = {item["name"]: self.repos / item["directory"] for item in self.entries}
        selected = [paths[name].relative_to(self.host).as_posix() for name in names]
        run_git(
            "-c",
            "url.git@github.com:.insteadOf=https://github.com/",
            "submodule",
            "--quiet",
            "update",
            "--init",
            "--checkout",
            "--",
            *selected,
            cwd=self.host,
        )
        return paths


def make_pinned_workspace(
    base: Path,
    *,
    name: str = "opentlv-workspace",
    entries: Sequence[Mapping[str, str]] = VALID_ENTRIES,
) -> PinnedWorkspace:
    """Create remotes for ``entries`` and a host whose Gitlinks pin them.

    The remotes are created under ``<base>/remotes`` and the host checkout
    at ``<base>/parent/<name>``, as one commit that ignores ``build/``. Call
    :func:`isolate_git` with ``remotes=<base>/remotes`` first, so that the
    SSH remotes are served from the fixtures.
    """
    remotes = base / "remotes"
    sources: dict[str, Path] = {}
    revisions: dict[str, str] = {}
    for item in entries:
        bare = make_remote(remotes, item["owner"], item["name"])
        # Like GitHub, serve any commit reachable from a branch, also to
        # clients that use protocol version 0.
        run_git("config", "uploadpack.allowReachableSHA1InWant", "true", cwd=bare)
        source = base / "sources" / item["owner"] / item["name"]
        sources[item["name"]] = source
        revisions[item["name"]] = run_git("rev-parse", "HEAD", cwd=source).strip()
    host = make_host(
        base / "parent",
        name=name,
        entries=entries,
        revisions=[revisions[item["name"]] for item in entries],
    )
    write_text(host / ".gitignore", "build/\n")
    commit_all(host, "Add fixture workspace")
    return PinnedWorkspace(host, remotes, sources, revisions, entries)


# The provenance report format of docs/integration.md, written out here
# instead of imported, so that a change to the code that the document does
# not describe fails the tests.
#
# scripts/release_gate.py loads this module to check released evidence with
# report_violations(), smoke_report_violations(), and
# full_report_violations(). Keep the module loadable with only the standard
# library and the scripts package, and keep the oracles free of fixtures.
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
REPORT_SCHEMA_VERSION = 2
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
    if report["scenario"] not in ("existing", "remote"):
        found.append(f"scenario: {report['scenario']!r} is not existing or remote")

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


# The Core smoke report format of docs/integration.md, written out here
# instead of imported, like the provenance report format above.
SMOKE_KEYS = (
    "schema",
    "schema_version",
    "status",
    "scenario",
    "workspace",
    "repository",
    "toolchain",
    "steps",
    "source_unchanged",
    "problems",
)
SMOKE_SCHEMA = "opentlv-core-smoke"
SMOKE_SCHEMA_VERSION = 2
SMOKE_TOOLCHAIN_KEYS = ("system", "machine", "cmake", "c_compiler", "cxx_compiler")
SMOKE_STEPS = (
    "configure",
    "build",
    "install",
    "examples-configure",
    "examples-build",
    "examples-test",
    "examples-output",
)
SMOKE_STEP_KEYS = ("name", "outcome", "exit_status", "command", "log", "problem")
SMOKE_SOURCE = "core smoke"
CMAKE_SOURCE = "cmake"


def smoke_report_violations(report: object) -> list[str]:
    """Return how ``report`` breaks the documented Core smoke report format.

    The report is the parsed JSON of ``scripts/run_core_smoke.py``. An empty
    list means that it follows the "Smoke report" section of
    docs/integration.md: the keys and their order, the values, the order and
    outcomes of the steps, and the agreement between the status, the
    evidence, the steps, and the problems.
    """
    found: list[str] = []
    if not _has_keys(found, "report", report, SMOKE_KEYS):
        return found
    assert isinstance(report, dict)
    if report["schema"] != SMOKE_SCHEMA:
        found.append(f"schema: {report['schema']!r} is not {SMOKE_SCHEMA!r}")
    version = report["schema_version"]
    if type(version) is not int or version != SMOKE_SCHEMA_VERSION:
        found.append(f"schema_version: {version!r} is not {SMOKE_SCHEMA_VERSION}")
    status = report["status"]
    if status not in ("passed", "failed", "unavailable"):
        found.append(f"status: {status!r} is not a documented status")
    if report["scenario"] not in ("existing", "remote"):
        found.append(f"scenario: {report['scenario']!r} is not existing or remote")

    problems = report["problems"]
    messages: list[tuple[object, object]] = []
    if not isinstance(problems, list):
        found.append("problems: is not a list")
        problems = []
    for index, problem in enumerate(problems):
        name = f"problems[{index}]"
        if not _has_keys(found, name, problem, PROBLEM_KEYS):
            continue
        if not _is_text(problem["source"]) or not _is_text(problem["message"]):
            found.append(f"{name}: has no source or no message")
        if problem["location"] is not None and not _is_text(problem["location"]):
            found.append(f"{name}.location: is not null or a non-empty string")
        messages.append((problem["source"], problem["message"]))

    workspace = report["workspace"]
    workspace_verified = False
    if _has_keys(found, "workspace", workspace, WORKSPACE_KEYS):
        workspace_verified = workspace["status"] == "verified"
        _check_evidence(found, "workspace", workspace, WORKSPACE_CHECKS)
        if workspace["revision"] is not None and not _is_sha(workspace["revision"]):
            found.append("workspace.revision: is not null or a full SHA")
        if workspace_verified and workspace["revision"] is None:
            found.append("workspace.revision: is null, but the workspace is verified")
        _check_listed(
            found, "workspace", (HOST_CHECKOUT_SOURCE, workspace["problem"]), messages
        )

    repository = report["repository"]
    repository_verified = False
    if repository is not None and _has_keys(
        found, "repository", repository, REPOSITORY_KEYS
    ):
        repository_verified = repository["status"] == "verified"
        _check_repository(found, "repository", repository)
        if isinstance(repository["expected"], dict):
            source = repository["expected"].get("repository")
            _check_listed(
                found, "repository", (source, repository["problem"]), messages
            )

    toolchain = report["toolchain"]
    if _has_keys(found, "toolchain", toolchain, SMOKE_TOOLCHAIN_KEYS):
        assert isinstance(toolchain, dict)
        for key, value in toolchain.items():
            if value is not None and not _is_text(value):
                found.append(f"toolchain.{key}: is not null or a non-empty string")

    steps = report["steps"]
    codes = ""
    if not isinstance(steps, list) or len(steps) != len(SMOKE_STEPS):
        found.append(f"steps: is not a list of the {len(SMOKE_STEPS)} steps")
        steps = []
    for index, (step, expected) in enumerate(zip(steps, SMOKE_STEPS, strict=False)):
        name = f"steps[{index}]"
        if not _has_keys(found, name, step, SMOKE_STEP_KEYS):
            codes += "?"
            continue
        if step["name"] != expected:
            found.append(f"{name}.name: {step['name']!r} is not {expected!r}")
        outcome = step["outcome"]
        codes += _OUTCOME_CODES.get(outcome, "?")
        ran = (step["exit_status"], step["command"], step["log"])
        if outcome == "not-run":
            if ran != (None, None, None) or step["problem"] is not None:
                found.append(f"{name}: did not run, but records a run")
            continue
        command = step["command"]
        if not isinstance(command, list) or not all(_is_text(part) for part in command):
            found.append(f"{name}.command: is not a list of strings")
        if step["log"] != f"logs/{expected}.log":
            found.append(f"{name}.log: {step['log']!r} is not the log of the step")
        exit_status = step["exit_status"]
        if exit_status is not None and type(exit_status) is not int:
            found.append(f"{name}.exit_status: is not null or an integer")
        if outcome == "passed" and (exit_status != 0 or step["problem"] is not None):
            found.append(f"{name}: passed, but has a problem or a non-zero status")
        if outcome == "failed":
            if not _is_text(step["problem"]):
                found.append(f"{name}: failed without a problem")
            elif (SMOKE_SOURCE, step["problem"]) not in messages:
                found.append(f"{name}.problem: is not listed under problems")
    if "?" in codes or _OUTCOMES.fullmatch(codes) is None:
        found.append("steps: has an undocumented outcome or a step after a failure")

    unchanged = report["source_unchanged"]
    any_ran = bool(codes.strip("N"))
    if (unchanged is None) == any_ran or (
        unchanged is not None and type(unchanged) is not bool
    ):
        found.append("source_unchanged: is not a boolean exactly when a step ran")

    should_pass = (
        workspace_verified
        and repository_verified
        and codes == "P" * len(SMOKE_STEPS)
        and unchanged is True
        and not problems
    )
    if (status == "passed") != should_pass:
        found.append("status: passed does not match the evidence")
    if status == "unavailable" and not (
        workspace_verified
        and repository_verified
        and not any_ran
        and isinstance(toolchain, dict)
        and toolchain.get("cmake") is None
        and [source for source, _ in messages] == [CMAKE_SOURCE]
    ):
        found.append(
            "status: is unavailable, but a check failed, a step ran, or a "
            "problem other than the missing toolchain is listed"
        )
    if status in ("failed", "unavailable") and not problems:
        found.append("problems: is empty, but the smoke did not pass")
    return found


# The aggregated report format of docs/integration.md, written out here
# instead of imported, like the formats above.
FULL_KEYS = (
    "schema",
    "schema_version",
    "status",
    "workspace",
    "options",
    "platform",
    "runs",
    "repositories",
    "durations_ms",
    "problems",
)
FULL_SCHEMA = "opentlv-full-integration"
FULL_SCHEMA_VERSION = 2
FULL_OPTIONS_KEYS = ("transport", "core_smoke")
FULL_PLATFORM_KEYS = ("system", "machine", "python")
FULL_RUN_KEYS = ("name", "scope", "scenario", "outcome", "exit_status", "report")
FULL_RUNS = ("existing", "remote", "core-smoke")
FULL_REPOSITORY_KEYS = (
    "directory",
    "repository",
    "revision",
    "actual",
    "verified_in",
    "contract",
    "coverage",
)
FULL_DURATION_KEYS = (*FULL_RUNS, "total")
FULL_PROBLEM_KEYS = ("run", "source", "location", "message")
_SCENARIO_OUTCOMES = ("passed", "failed", "rejected")
_SMOKE_OUTCOMES = ("passed", "failed", "unavailable", "rejected", "not-requested")
# The exit status that each outcome of accepted evidence comes with.
_SCENARIO_EXITS = {"passed": 0, "failed": 1}
_SMOKE_EXITS = {"passed": 0, "failed": 1, "unavailable": 3}


def full_report_violations(report: object) -> list[str]:
    """Return how ``report`` breaks the documented aggregated report format.

    The report is the parsed JSON of ``scripts/run_full_integration.py``. An
    empty list means that it follows the "Aggregated report" section of
    docs/integration.md: the keys and their order, the values, the runs and
    their outcomes and exit statuses, the coverage of each repository, and
    the agreement between the status and the evidence and problems.
    """
    found: list[str] = []
    if not _has_keys(found, "report", report, FULL_KEYS):
        return found
    assert isinstance(report, dict)
    if report["schema"] != FULL_SCHEMA:
        found.append(f"schema: {report['schema']!r} is not {FULL_SCHEMA!r}")
    version = report["schema_version"]
    if type(version) is not int or version != FULL_SCHEMA_VERSION:
        found.append(f"schema_version: {version!r} is not {FULL_SCHEMA_VERSION}")
    status = report["status"]
    if status not in ("passed", "failed"):
        found.append(f"status: {status!r} is not passed or failed")

    workspace = report["workspace"]
    revision = None
    if _has_keys(found, "workspace", workspace, ("revision",)):
        assert isinstance(workspace, dict)
        revision = workspace["revision"]
        if revision is not None and not _is_sha(revision):
            found.append("workspace.revision: is not null or a full SHA")

    options = report["options"]
    requested = None
    if _has_keys(found, "options", options, FULL_OPTIONS_KEYS):
        assert isinstance(options, dict)
        if options["transport"] not in ("https", "ssh"):
            found.append("options.transport: is not https or ssh")
        requested = options["core_smoke"]
        if requested not in (None, "existing", "remote"):
            found.append("options.core_smoke: is not null, existing, or remote")

    platform_info = report["platform"]
    if _has_keys(found, "platform", platform_info, FULL_PLATFORM_KEYS):
        assert isinstance(platform_info, dict)
        for key, value in platform_info.items():
            if value is not None and not _is_text(value):
                found.append(f"platform.{key}: is not null or a non-empty string")

    outcomes = _check_runs(found, report["runs"], requested)
    smoke_passed = outcomes.get("core-smoke") == "passed"
    complete = _check_full_repositories(found, report["repositories"], smoke_passed)

    durations = report["durations_ms"]
    if _has_keys(found, "durations_ms", durations, FULL_DURATION_KEYS):
        assert isinstance(durations, dict)
        for key, value in durations.items():
            if value is not None and (type(value) is not int or value < 0):
                found.append(f"durations_ms.{key}: is not null or a whole number")
        if durations["total"] is None:
            found.append("durations_ms.total: is null")
        if requested is None and durations["core-smoke"] is not None:
            found.append("durations_ms.core-smoke: is set, but no smoke was requested")

    problems = report["problems"]
    if not isinstance(problems, list):
        found.append("problems: is not a list")
        problems = []
    for index, problem in enumerate(problems):
        name = f"problems[{index}]"
        if not _has_keys(found, name, problem, FULL_PROBLEM_KEYS):
            continue
        if problem["run"] is not None and problem["run"] not in FULL_RUNS:
            found.append(f"{name}.run: is not null or a run")
        if not _is_text(problem["source"]) or not _is_text(problem["message"]):
            found.append(f"{name}: has no source or no message")
        if problem["location"] is not None and not _is_text(problem["location"]):
            found.append(f"{name}.location: is not null or a non-empty string")

    should_pass = (
        outcomes.get("existing") == "passed"
        and outcomes.get("remote") == "passed"
        and outcomes.get("core-smoke") in ("passed", "not-requested")
        and complete
        and _is_sha(revision)
        and not problems
    )
    if status == "passed" and not should_pass:
        found.append("status: is passed, but the evidence or the problems disagree")
    if status == "failed" and not problems:
        found.append("problems: is empty, but the run failed")
    return found


def _check_runs(found: list[str], runs: object, requested: object) -> dict[str, object]:
    """Check the runs and return the outcome of each run by its name."""
    outcomes: dict[str, object] = {}
    if not isinstance(runs, list) or len(runs) != len(FULL_RUNS):
        found.append(f"runs: is not a list of the {len(FULL_RUNS)} runs")
        return outcomes
    for index, (run, expected) in enumerate(zip(runs, FULL_RUNS, strict=True)):
        name = f"runs[{index}]"
        if not _has_keys(found, name, run, FULL_RUN_KEYS):
            continue
        assert isinstance(run, dict)
        if run["name"] != expected:
            found.append(f"{name}.name: {run['name']!r} is not {expected!r}")
            continue
        outcome = run["outcome"]
        outcomes[expected] = outcome
        exit_status = run["exit_status"]
        if exit_status is not None and type(exit_status) is not int:
            found.append(f"{name}.exit_status: is not null or an integer")
        report = run["report"]
        if expected == "core-smoke":
            documented, exits = _SMOKE_OUTCOMES, _SMOKE_EXITS
            scope, scenario = "core-runtime", requested
            path = "core-smoke/report.json"
        else:
            documented, exits = _SCENARIO_OUTCOMES, _SCENARIO_EXITS
            scope, scenario, path = "checkout-provenance", expected, f"{expected}.json"
        if run["scope"] != scope:
            found.append(f"{name}.scope: {run['scope']!r} is not {scope!r}")
        if run["scenario"] != scenario:
            found.append(f"{name}.scenario: {run['scenario']!r} is not {scenario!r}")
        if outcome not in documented:
            found.append(f"{name}.outcome: {outcome!r} is not documented")
        if report is not None and report != path:
            found.append(f"{name}.report: {report!r} is not null or {path!r}")
        if exit_status is None and report is not None:
            found.append(f"{name}.report: is set, but the run did not start")
        if outcome in exits and (exit_status != exits[outcome] or report is None):
            found.append(
                f"{name}: is {outcome}, but its exit status is not "
                f"{exits[outcome]} or it has no report"
            )
        if expected == "core-smoke" and (
            (outcome == "not-requested") != (requested is None)
            or (outcome == "not-requested" and (exit_status, report) != (None, None))
        ):
            found.append(f"{name}: not-requested does not match the options")
    return outcomes


def _check_full_repositories(
    found: list[str], entries: object, smoke_passed: bool
) -> bool:
    """Check the repository entries and return whether every one is covered."""
    if not isinstance(entries, list):
        found.append("repositories: is not a list")
        return False
    complete = bool(entries)
    for index, item in enumerate(entries):
        name = f"repositories[{index}]"
        if not _has_keys(found, name, item, FULL_REPOSITORY_KEYS):
            complete = False
            continue
        assert isinstance(item, dict)
        if not _is_text(item["directory"]) or not _is_text(item["repository"]):
            found.append(f"{name}: has no directory or no repository")
        if not _is_sha(item["revision"]):
            found.append(f"{name}.revision: is not a full SHA")
        actual = item["actual"]
        if _has_keys(found, f"{name}.actual", actual, FULL_RUNS):
            assert isinstance(actual, dict)
            for key, value in actual.items():
                if value is not None and not _is_sha(value):
                    found.append(f"{name}.actual.{key}: is not null or a full SHA")
        verified = item["verified_in"]
        if not isinstance(verified, list) or verified not in (
            [],
            ["existing"],
            ["remote"],
            ["existing", "remote"],
        ):
            found.append(f"{name}.verified_in: is not a list of scenarios in order")
            verified = []
        elif isinstance(actual, dict) and any(
            actual.get(scenario) != item["revision"] for scenario in verified
        ):
            found.append(f"{name}.actual: differs from the pin in a verifying scenario")
        contract = item["contract"]
        if contract not in (None, "none", "core-smoke"):
            found.append(f"{name}.contract: {contract!r} is not documented")
        coverage = item["coverage"]
        both = verified == ["existing", "remote"]
        expected = (
            "incomplete"
            if not both
            else (
                "runtime"
                if contract == "core-smoke" and smoke_passed
                else "checkout-only"
            )
        )
        if coverage != expected:
            found.append(f"{name}.coverage: {coverage!r} is not {expected!r}")
        if (
            coverage == "runtime"
            and isinstance(actual, dict)
            and actual.get("core-smoke") != item["revision"]
        ):
            found.append(f"{name}.actual.core-smoke: is not the pin, but runtime")
        complete = complete and both and contract is not None
    return complete


# A fake CMake and CTest for the Core smoke. They act on the paths that the
# smoke passes, so the smoke can run without CMake or a compiler. Variables
# change what they do:
#   FAKE_SMOKE_FAIL     the step that fails with exit status 2
#   FAKE_SMOKE_SLEEP    the step that sleeps for 60 seconds
#   FAKE_SMOKE_VERSION  the output of cmake --version
#   FAKE_SMOKE_PACKAGE  the OpenTLV_DIR that the examples record
#   FAKE_SMOKE_TESTS    JSON: the tests that ctest lists, as name to output
#   FAKE_SMOKE_TOUCH    a file name that the configure step creates in the source
#   FAKE_SMOKE_RECORD   a file that receives each command and its environment
FAKE_SMOKE_TOOL = r"""import json
import os
import shutil
import sys
import time
from pathlib import Path

tool, args = sys.argv[1], sys.argv[2:]
expected = {
    "opentlv-write": "12 34 00 03 AA BB CC",
    "opentlv-read": "tag 12 34, value AA BB CC",
    "opentlv-write-cpp": "12 34 00 03 AA BB CC",
}
if tool == "example":
    outputs = json.loads(os.environ.get("FAKE_SMOKE_TESTS") or json.dumps(expected))
    text = outputs[args[0]]
    if text == "<fail>":
        sys.exit(4)
    print(text)
    sys.exit(0)
if args == ["--version"]:
    print(os.environ.get("FAKE_SMOKE_VERSION", "cmake version 3.31.6"))
    print()
    print("CMake suite maintained and supported by Kitware (kitware.com/cmake).")
    sys.exit(0)

record = os.environ.get("FAKE_SMOKE_RECORD")
if tool == "ctest":
    step = "examples-test" if "-V" in args else "examples-output"
elif args[0] == "-S":
    source = Path(args[1])
    step = "examples-configure" if source.name == "examples" else "configure"
elif args[0] == "--build":
    step = "examples-build" if Path(args[1]).name == "build-examples" else "build"
else:
    step = "install"
if record:
    with open(record, "a", encoding="utf-8") as stream:
        variables = sorted(
            key.upper()
            for key in os.environ
            if key.upper() in ("DESTDIR", "OPENTLV_DIR", "MSBUILDDISABLENODEREUSE")
        )
        stream.write(json.dumps([step, tool, args, os.getcwd(), variables]) + "\n")
if os.environ.get("FAKE_SMOKE_SLEEP") == step:
    time.sleep(60)
if os.environ.get("FAKE_SMOKE_FAIL") == step:
    print(f"fake {step} failure", file=sys.stderr)
    sys.exit(2)

if step == "configure":
    Path(args[3]).mkdir(parents=True, exist_ok=True)
    touch = os.environ.get("FAKE_SMOKE_TOUCH")
    if touch:
        (Path(args[1]) / touch).write_text("changed\n", encoding="utf-8")
    print("-- The C compiler identification is Fake 1.0")
    print(f"-- Build files have been written to: {Path(args[3]).as_posix()}")
elif step == "install":
    package = Path(args[args.index("--prefix") + 1]) / "lib" / "cmake" / "OpenTLV"
    package.mkdir(parents=True, exist_ok=True)
    (package / "OpenTLVConfig.cmake").write_text("", encoding="utf-8")
    print(f"-- Installing: {package / 'OpenTLVConfig.cmake'}")
elif step == "examples-configure":
    build = Path(args[3])
    build.mkdir(parents=True, exist_ok=True)
    prefix = next(item for item in args if item.startswith("-DCMAKE_PREFIX_PATH="))
    package = os.environ.get("FAKE_SMOKE_PACKAGE") or (
        Path(prefix.split("=", 1)[1]) / "lib" / "cmake" / "OpenTLV"
    ).as_posix()
    (build / "CMakeCache.txt").write_text(
        f"CMAKE_BUILD_TYPE:STRING=Release\nOpenTLV_DIR:PATH={package}\n",
        encoding="utf-8",
    )
    print("-- The C compiler identification is Fake 1.0")
    print("-- The CXX compiler identification is Fake++ 2.0")
elif step == "examples-build":
    # Like the real examples, the programs are built into the build tree.
    shutil.copyfile(__file__, Path(args[1]) / "example.py")
    print("fake examples-build")
elif step == "examples-output":
    names = json.loads(os.environ.get("FAKE_SMOKE_TESTS") or json.dumps(expected))
    # Like CTest, list paths with / as the separator on every platform.
    program = (Path.cwd() / "example.py").as_posix()
    tests = [
        {
            "name": name,
            "command": [Path(sys.executable).as_posix(), program, "example", name],
            "properties": [
                {"name": "WORKING_DIRECTORY", "value": Path.cwd().as_posix()}
            ],
        }
        for name in names
    ]
    print(json.dumps({"kind": "ctestInfo", "version": {"major": 1}, "tests": tests}))
else:
    print(f"fake {step}")
"""


def make_fake_cmake(directory: Path) -> Path:
    """Create a fake CMake and CTest in ``directory`` and return the CMake path.

    On Windows they are batch files, ``cmake.cmd`` and ``ctest.cmd``, and
    elsewhere shell scripts, ``cmake`` and ``ctest``. Both run
    :data:`FAKE_SMOKE_TOOL` with the current interpreter.
    """
    directory.mkdir(parents=True, exist_ok=True)
    script = directory / "fake_smoke_tool.py"
    write_text(script, FAKE_SMOKE_TOOL)
    for tool in ("cmake", "ctest"):
        if sys.platform == "win32":
            path = directory / f"{tool}.cmd"
            lines = (
                f'@"{sys.executable}" "{script}" {tool} %*',
                "@exit /b %ERRORLEVEL%",
            )
            # Batch files keep CRLF line endings.
            path.write_bytes("".join(f"{line}\r\n" for line in lines).encode())
        else:
            path = directory / tool
            write_text(
                path, f'#!/bin/sh\nexec "{sys.executable}" "{script}" {tool} "$@"\n'
            )
            path.chmod(0o755)
    suffix = ".cmd" if sys.platform == "win32" else ""
    return directory / f"cmake{suffix}"


def fake_toolchain_commands(directory: Path) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return command prefixes that run the fake CMake and CTest directly.

    The interpreter runs :data:`FAKE_SMOKE_TOOL` without a batch file or
    shell in between, so a time limit stops the tool itself.
    """
    directory.mkdir(parents=True, exist_ok=True)
    script = directory / "fake_smoke_tool.py"
    write_text(script, FAKE_SMOKE_TOOL)
    return (
        (sys.executable, str(script), "cmake"),
        (sys.executable, str(script), "ctest"),
    )
