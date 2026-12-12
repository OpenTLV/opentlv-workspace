# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Read and validate the managed repositories from .gitmodules and Gitlinks.

The workspace manages each component repository as a Git submodule under
``repos/``. The versioned ``.gitmodules`` names each repository by its
canonical HTTPS URL and its path, and the Gitlink at that path pins the
commit. The rules are defined in the "Submodule layout" section of
docs/layout.md.

Both are read from Git objects, never from the work tree: from the tree of a
commit, such as an integration or release candidate, or from the index, as a
pre-commit check sees the next commit. A local ``ignore`` setting, a
submodule work tree, or an uninitialized submodule therefore never changes
what is read. Validation collects every problem it finds instead of stopping
at the first one, so a single run reports everything that needs to be
fixed.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from opentlv_workspace.diagnostics import Diagnostic
from opentlv_workspace.git import GitError, query_git

GITMODULES_FILE = ".gitmodules"
GITLINKS_SOURCE = "Gitlinks"
REPOS_DIRECTORY = "repos"

HOST_IDENTITY = "github.com/OpenTLV/opentlv-workspace"

# The keys of a .gitmodules entry and the only value of ``ignore``.
ENTRY_KEYS = ("path", "url", "ignore")
IGNORE_VALUE = "all"

GITLINK_MODE = "160000"

# Global options of every read: replace objects are disabled, so the
# objects are the ones their names identify, and no optional lock or file
# system monitor is used.
READ_OPTIONS = (
    "--no-replace-objects",
    "--no-optional-locks",
    "-c",
    "core.fsmonitor=false",
)

Report = Callable[[str | None, str], None]

_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_OWNER = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?")
_NAME = re.compile(r"[A-Za-z0-9._-]+")
_FULL_SHA = re.compile(r"[0-9a-f]{40}")
_HEX = re.compile(r"[0-9A-Fa-f]+")
_NULL_SHA = "0" * 40
# Characters of ref names and revision expressions such as main, v1.0.0,
# refs/heads/main, origin/main, HEAD~1, or main@{1}.
_REF_LIKE = re.compile(r"[A-Za-z0-9._/@{}^~+-]+")
_CANONICAL_URL = re.compile(
    r"https://(?P<host>[^/]+)/(?P<owner>[^/]+)/(?P<name>[^/]+)\.git"
)
_KEY = re.compile(r"submodule\.(?P<name>.+)\.(?P<key>[^.]+)", re.DOTALL)
_WINDOWS_RESERVED_NAMES = frozenset(
    ["CON", "PRN", "AUX", "NUL"]
    + [f"COM{digit}" for digit in range(1, 10)]
    + [f"LPT{digit}" for digit in range(1, 10)]
)


@dataclass(frozen=True)
class RepositoryIdentity:
    """The host, owner, and name that identify a repository."""

    host: str
    owner: str
    name: str

    @property
    def identity(self) -> str:
        """The identity as written, such as ``github.com/OpenTLV/opentlv``."""
        return f"{self.host}/{self.owner}/{self.name}"

    @property
    def identity_key(self) -> str:
        """The identity in the case-insensitive form used for comparison."""
        return self.identity.lower()


@dataclass(frozen=True)
class Repository(RepositoryIdentity):
    """A managed repository; ``directory`` is its directory under ``repos/``."""

    directory: str

    @property
    def path(self) -> str:
        """The submodule path in the workspace, such as ``repos/opentlv``."""
        return f"{REPOS_DIRECTORY}/{self.directory}"


@dataclass(frozen=True)
class Submodule:
    """A managed repository and the commit that its Gitlink pins."""

    repository: Repository
    revision: str


@dataclass(frozen=True)
class SubmoduleResult:
    """The outcome of reading the submodules.

    ``submodules`` holds the well-formed entries in ``.gitmodules`` order.
    It is complete only if ``diagnostics`` is empty.
    """

    submodules: tuple[Submodule, ...]
    diagnostics: tuple[Diagnostic, ...]

    @property
    def valid(self) -> bool:
        return not self.diagnostics

    @property
    def repositories(self) -> tuple[Repository, ...]:
        return tuple(submodule.repository for submodule in self.submodules)


@dataclass(frozen=True)
class _Entry:
    """The values of one ``.gitmodules`` entry, as written."""

    name: str
    values: dict[str, list[str]]


def read_submodules(
    root: Path, git: Path, *, revision: str | None = None
) -> SubmoduleResult:
    """Read and validate the submodules of the workspace checkout ``root``.

    With ``revision``, a full commit SHA, ``.gitmodules`` and the Gitlinks
    are read from the tree of that commit; without it, from the index.
    ``git`` is the Git executable. Every read is read-only.
    """
    diagnostics: list[Diagnostic] = []

    def report_file(location: str | None, message: str) -> None:
        diagnostics.append(Diagnostic(GITMODULES_FILE, location, message))

    def report_link(location: str | None, message: str) -> None:
        diagnostics.append(Diagnostic(GITLINKS_SOURCE, location, message))

    try:
        entries = _read_entries(root, git, revision, report_file)
        gitlinks = _read_gitlinks(root, git, revision, report_link)
    except GitError as error:
        return SubmoduleResult(
            (), (Diagnostic(GITMODULES_FILE, None, f"cannot be read: {error}"),)
        )
    if entries is None or gitlinks is None:
        return SubmoduleResult((), tuple(diagnostics))

    repositories = [
        repository
        for repository in (_check_entry(entry, report_file) for entry in entries)
        if repository is not None
    ]
    if not entries:
        report_file(None, "lists no submodule; the workspace manages at least one")
    _check_host(repositories, report_file)
    _check_uniqueness(repositories, report_file)
    _check_order(repositories, report_file)

    submodules = _pair_gitlinks(entries, repositories, gitlinks, report_link)
    return SubmoduleResult(tuple(submodules), tuple(diagnostics))


def canonical_url(repository: RepositoryIdentity) -> str:
    """Return the versioned URL of ``repository`` in ``.gitmodules``."""
    return f"https://{repository.host}/{repository.owner}/{repository.name}.git"


def revision_problem(value: str) -> str | None:
    """Describe why ``value`` is not a full commit SHA, or return ``None``."""
    if _FULL_SHA.fullmatch(value):
        if value == _NULL_SHA:
            return "is the null object ID, not a commit"
        return None
    if _HEX.fullmatch(value):
        if len(value) == 40:
            return "must be written in lowercase"
        if len(value) < 40:
            return (
                f"is an abbreviated commit SHA of {len(value)} digits; "
                "write all 40 hexadecimal digits"
            )
        return (
            f"has {len(value)} hexadecimal digits; a full commit SHA has "
            "exactly 40, and SHA-256 object IDs are not supported"
        )
    if _REF_LIKE.fullmatch(value):
        return (
            "is a branch, tag, or other Git ref or revision expression, which "
            "can move; use the full 40-digit commit SHA"
        )
    return "is not a commit SHA; write the full 40-digit lowercase hexadecimal SHA"


def host_problem(value: str) -> str | None:
    labels = value.split(".")
    if len(value) > 253 or not all(_HOST_LABEL.fullmatch(item) for item in labels):
        return (
            "is not a lowercase DNS host name; write only the host, such as "
            "'github.com', without a port, user name, or path"
        )
    return None


def owner_problem(value: str) -> str | None:
    if not _OWNER.fullmatch(value):
        return (
            "may contain only ASCII letters, digits, and hyphens, "
            "and must not start or end with a hyphen"
        )
    return None


def name_problem(value: str) -> str | None:
    if not _NAME.fullmatch(value):
        return "may contain only ASCII letters, digits, '.', '_', and '-'"
    if value in (".", ".."):
        return "is not a repository name"
    if value.lower().endswith(".git"):
        return "must not end with '.git'"
    return None


def directory_problem(value: str) -> str | None:
    """Describe why ``value`` cannot be a directory under ``repos/``."""
    problem = name_problem(value)
    if problem is not None:
        return problem
    if value.startswith("-"):
        return "must not start with '-', which tools could read as an option"
    if value.endswith("."):
        return "must not end with '.', which Windows removes"
    if value.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES:
        return "is a Windows reserved device name"
    return None


def _query(root: Path, git: Path, *args: str) -> tuple[int, str]:
    result = query_git(git, root, *args, options=READ_OPTIONS)
    return result.returncode, result.stdout


def _read_entries(
    root: Path, git: Path, revision: str | None, report: Report
) -> list[_Entry] | None:
    """Return the entries of ``.gitmodules`` in file order, or ``None``."""
    blob = f"{revision}:{GITMODULES_FILE}" if revision else f":{GITMODULES_FILE}"
    where = f"the commit {revision}" if revision else "the index"
    status, _ = _query(root, git, "cat-file", "-e", blob)
    if status != 0:
        report(None, f"not found in {where}; the workspace root must contain it")
        return None
    status, output = _query(
        root, git, "config", "--no-includes", "--blob", blob, "--list", "-z"
    )
    if status != 0:
        report(
            None,
            f"is not valid Git configuration syntax (git config failed with "
            f"exit status {status})",
        )
        return None

    entries: dict[str, _Entry] = {}
    for item in output.split("\0"):
        if not item:
            continue
        key, _, value = item.partition("\n")
        match = _KEY.fullmatch(key)
        if match is None:
            report(
                key,
                "unknown section or key; the file contains only "
                '[submodule "<name>"] sections',
            )
            continue
        entry = entries.setdefault(match["name"], _Entry(match["name"], {}))
        entry.values.setdefault(match["key"], []).append(value)
    return list(entries.values())


def _read_gitlinks(
    root: Path, git: Path, revision: str | None, report: Report
) -> dict[str, str] | None:
    """Return each Gitlink path and its commit, or ``None`` if unreadable."""
    if revision:
        status, output = _query(
            root, git, "ls-tree", "-r", "-z", "--full-tree", revision
        )
        name = "ls-tree"
    else:
        status, output = _query(root, git, "ls-files", "--stage", "-z")
        name = "ls-files"
    if status != 0:
        report(None, f"cannot be listed: git {name} failed with exit status {status}")
        return None

    gitlinks: dict[str, str] = {}
    for item in output.split("\0"):
        if not item:
            continue
        info, _, path = item.partition("\t")
        fields = info.split()
        if not path or len(fields) != 3:
            report(None, f"cannot be listed: git {name} printed unexpected output")
            return None
        # ls-tree prints the mode, type, and object name; ls-files --stage
        # prints the mode, object name, and stage.
        if revision:
            mode, kind, object_name = fields
            unexpected = mode == GITLINK_MODE and kind != "commit"
            conflict = False
        else:
            mode, object_name, stage = fields
            unexpected = False
            conflict = stage != "0"
        if mode != GITLINK_MODE:
            continue
        if unexpected:
            report(None, f"cannot be listed: git {name} printed unexpected output")
            return None
        if conflict:
            report(path, "has an unresolved merge conflict; resolve it first")
            continue
        gitlinks[path] = object_name
    return gitlinks


def _check_entry(entry: _Entry, report: Report) -> Repository | None:
    location = f"submodule {entry.name!r}"
    valid = True
    for key, values in entry.values.items():
        if key not in ENTRY_KEYS:
            report(
                f"{location}: {key}",
                f"unknown key; an entry has only {', '.join(ENTRY_KEYS)}",
            )
            valid = False
        elif len(values) > 1:
            report(f"{location}: {key}", "is set more than once")
            valid = False
    for key in ENTRY_KEYS:
        if key not in entry.values:
            report(location, f"missing required key {key!r}")
            valid = False
    if not valid:
        return None

    path = entry.values["path"][0]
    url = entry.values["url"][0]
    ignore = entry.values["ignore"][0]
    if ignore != IGNORE_VALUE:
        report(
            f"{location}: ignore",
            f"is {ignore!r}; every submodule sets ignore = {IGNORE_VALUE}",
        )
        valid = False

    directory = _directory(path)
    if directory is None:
        report(
            f"{location}: path",
            f"{path!r} must be {REPOS_DIRECTORY}/<name>, a directory directly "
            f"under {REPOS_DIRECTORY}/",
        )
        return None
    problem = directory_problem(directory)
    if problem is not None:
        report(f"{location}: path", f"{path!r}: the directory {problem}")
        return None
    if entry.name != path:
        report(location, f"the submodule name must equal its path {path!r}")
        valid = False

    identity = _url_identity(url)
    if isinstance(identity, str):
        report(f"{location}: url", f"{url!r} {identity}")
        return None
    if identity.name != directory:
        report(
            f"{location}: path",
            f"{path!r} must use the repository name: {REPOS_DIRECTORY}/{identity.name}",
        )
        valid = False
    if not valid:
        return None
    return Repository(identity.host, identity.owner, identity.name, directory)


def _directory(path: str) -> str | None:
    prefix = f"{REPOS_DIRECTORY}/"
    if not path.startswith(prefix):
        return None
    directory = path[len(prefix) :]
    if not directory or "/" in directory or "\\" in directory:
        return None
    return directory


def _url_identity(url: str) -> RepositoryIdentity | str:
    """Return the identity of the canonical ``url``, or what is wrong with it."""
    match = _CANONICAL_URL.fullmatch(url)
    if match is None:
        return (
            "is not a canonical URL; write https://<host>/<owner>/<name>.git "
            "and configure SSH or other rewrites in your personal Git "
            "configuration"
        )
    for part, check in (
        ("host", host_problem),
        ("owner", owner_problem),
        ("name", name_problem),
    ):
        problem = check(match[part])
        if problem is not None:
            return f"has a {part} that {problem}"
    return RepositoryIdentity(match["host"], match["owner"], match["name"])


def _check_host(repositories: Sequence[Repository], report: Report) -> None:
    for repository in repositories:
        if repository.identity_key == HOST_IDENTITY.lower():
            report(
                f"submodule {repository.path!r}",
                f"identifies the workspace repository {HOST_IDENTITY}, which "
                "is never a managed repository",
            )


def _check_uniqueness(repositories: Sequence[Repository], report: Report) -> None:
    identities: dict[str, str] = {}
    directories: dict[str, str] = {}
    for repository in repositories:
        location = f"submodule {repository.path!r}"
        first = identities.setdefault(repository.identity_key, repository.path)
        if first != repository.path:
            report(
                location,
                f"duplicates the repository of {first!r}; identities are "
                "compared case-insensitively",
            )
        first = directories.setdefault(repository.directory.lower(), repository.path)
        if first != repository.path:
            report(
                location,
                f"collides with the path {first!r}; paths are compared "
                "case-insensitively",
            )


def _check_order(repositories: Sequence[Repository], report: Report) -> None:
    def key(repository: Repository) -> str:
        return repository.directory.lower()

    for index in range(1, len(repositories)):
        if key(repositories[index]) < key(repositories[index - 1]):
            expected = ", ".join(item.path for item in sorted(repositories, key=key))
            report(
                f"submodule {repositories[index].path!r}",
                f"is out of order; sort entries by path, ignoring case: {expected}",
            )
            return


def _pair_gitlinks(
    entries: Sequence[_Entry],
    repositories: Sequence[Repository],
    gitlinks: dict[str, str],
    report: Report,
) -> list[Submodule]:
    declared = {
        values[0]
        for entry in entries
        if (values := entry.values.get("path")) is not None
    }
    for path in gitlinks:
        if path not in declared:
            report(
                path,
                f"is a Gitlink without an entry in {GITMODULES_FILE}; add the "
                "submodule properly or remove the Gitlink",
            )
    submodules: list[Submodule] = []
    for repository in repositories:
        revision = gitlinks.get(repository.path)
        if revision is None:
            report(
                repository.path,
                f"has no Gitlink; {GITMODULES_FILE} lists it, so stage the "
                f"submodule commit with 'git add --force -- {repository.path}'",
            )
            continue
        problem = revision_problem(revision)
        if problem is not None:
            report(repository.path, f"{revision!r} {problem}")
            continue
        submodules.append(Submodule(repository, revision))
    return submodules
