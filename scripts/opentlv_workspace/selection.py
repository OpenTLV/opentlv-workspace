# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Select the checkouts that pinned integration uses.

Pinned integration uses one checkout of each managed repository, at the
commit that the Gitlink of the host commit pins, and of no other
repository. The repositories and pins are read from ``.gitmodules`` and the
Gitlinks in the tree of the host's ``HEAD`` commit, never from the index,
the work tree, or local submodule configuration. Two scenarios select the
checkouts. The rules are defined in the "Checkout scenarios" section of
docs/integration.md.

- Existing: the initialized submodule checkouts under ``repos/`` in the host
  checkout. They are never initialized, fetched, reset, checked out, or
  cleaned.
- Remote: a fresh checkout of each pinned commit in a new temporary
  directory, which :func:`remote_checkouts` removes when the caller is
  done with it. Every Git command has a time limit and never asks for
  credentials.

Both scenarios accept a checkout only if it passes
:func:`opentlv_workspace.verification.verify`: the right
``origin``, ``HEAD`` at the pinned commit, and a clean work tree without
untracked files. Diagnostics never repeat the output of Git, which can
contain credentials; a failed command is reported by its name and exit
status only.
"""

from __future__ import annotations

import os
import shutil
import stat
import sys
import tempfile
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from opentlv_workspace.checkouts import (
    GIT_SOURCE,
    HOST_SOURCE,
    ORIGIN,
    CheckoutState,
    Target,
)
from opentlv_workspace.diagnostics import Diagnostic
from opentlv_workspace.git import (
    QUERY_TIMEOUT_SECONDS,
    Git,
    GitError,
    discover_git,
    run_bounded,
)
from opentlv_workspace.remotes import DEFAULT_TRANSPORT, Transport, remote_url
from opentlv_workspace.submodules import (
    REPOS_DIRECTORY,
    Repository,
    Submodule,
    SubmoduleResult,
    read_submodules,
)
from opentlv_workspace.verification import Verification, read_head, verify

# Time limits of the remote scenario. Setting up an empty repository is
# local and fast; fetching downloads one commit and its tree; checking out
# writes the work tree.
SETUP_TIMEOUT_SECONDS = QUERY_TIMEOUT_SECONDS
FETCH_TIMEOUT_SECONDS = 600
CHECKOUT_TIMEOUT_SECONDS = 300

TEMPORARY_PREFIX = "opentlv-integration-"
TEMPORARY_SOURCE = "temporary directory"

# Local configuration of each remote checkout. It takes precedence over the
# user and system configuration, so no hook, background maintenance,
# file system monitor, or submodule update runs in or for the checkout.
# core.hooksPath is added per checkout and names its own hooks directory,
# which is never created.
_ISOLATION_CONFIG = (
    ("advice.detachedHead", "false"),
    ("core.fsmonitor", "false"),
    ("gc.auto", "0"),
    ("maintenance.auto", "false"),
    ("submodule.recurse", "false"),
)


class Scenario(StrEnum):
    """Where pinned integration takes its checkouts from."""

    EXISTING = "existing"
    REMOTE = "remote"


@dataclass(frozen=True)
class Component:
    """A managed repository, its pinned revision, and its remote URL."""

    repository: Repository
    revision: str
    url: str


@dataclass(frozen=True)
class IntegrationPlan:
    """The resolved inputs of pinned integration.

    ``components`` holds one entry per submodule, in ``.gitmodules`` order,
    with the remote URL of the chosen transport.
    """

    host: Path
    git: Git
    components: tuple[Component, ...]


@dataclass(frozen=True)
class SelectedCheckout:
    """The checkout of one component; ``problem`` explains why it is unusable.

    ``verification`` is the result of checkout verification, or ``None`` if
    it did not run, for example because the remote scenario could not check
    out the pinned commit.
    """

    component: Component
    path: Path
    problem: str | None = None
    verification: Verification | None = None

    @property
    def diagnostic(self) -> Diagnostic | None:
        """The problem as a diagnostic, or ``None`` if there is none."""
        if self.problem is None:
            return None
        return Diagnostic(
            self.component.repository.identity, str(self.path), self.problem
        )


@dataclass(frozen=True)
class Selection:
    """The checkouts of one scenario, one per component, in ``.gitmodules`` order.

    ``directory`` holds every checkout, each in the subdirectory named by
    its repository ``directory``: ``repos/`` in the host checkout for the
    existing scenario, or the temporary directory for the remote scenario.
    """

    scenario: Scenario
    directory: Path
    checkouts: tuple[SelectedCheckout, ...]

    @property
    def diagnostics(self) -> tuple[Diagnostic, ...]:
        """The problems of the unusable checkouts, in ``.gitmodules`` order."""
        return tuple(
            checkout.diagnostic
            for checkout in self.checkouts
            if checkout.diagnostic is not None
        )


class IntegrationError(Exception):
    """Raised with every problem that prevents pinned integration."""

    def __init__(self, diagnostics: Sequence[Diagnostic]) -> None:
        self.diagnostics = tuple(diagnostics)
        super().__init__("\n".join(str(item) for item in self.diagnostics))


def plan_integration(
    root: Path,
    transport: Transport = DEFAULT_TRANSPORT,
    *,
    git: Path | None = None,
    search_path: str | None = None,
) -> IntegrationPlan:
    """Resolve the pinned integration plan for the host checkout ``root``.

    The submodules are read from the tree of the commit at ``HEAD`` of
    ``root`` and must be valid. ``git`` and ``search_path`` are passed to
    :func:`opentlv_workspace.git.discover_git`. Building a plan creates,
    modifies, and removes nothing. Every check runs, and all problems are
    raised together in an :class:`IntegrationError`.
    """
    host = root.resolve()
    try:
        found = discover_git(git, search_path=search_path)
    except GitError as error:
        raise IntegrationError([Diagnostic(GIT_SOURCE, None, str(error))]) from None
    submodules = read_host_submodules(host, found.executable)
    if isinstance(submodules, Diagnostic):
        raise IntegrationError([submodules])
    if not submodules.valid:
        raise IntegrationError(submodules.diagnostics)
    return IntegrationPlan(host, found, components(submodules.submodules, transport))


def read_host_submodules(host: Path, git: Path) -> SubmoduleResult | Diagnostic:
    """Read the submodules from the tree of the commit at ``HEAD`` of ``host``.

    Returns a diagnostic instead if ``HEAD`` names no commit or Git fails.
    """
    try:
        revision, problem = read_head(
            host, git, "commit the workspace before integration"
        )
    except GitError as error:
        return Diagnostic(HOST_SOURCE, str(host), f"cannot be read: {error}")
    if revision is None:
        return Diagnostic(HOST_SOURCE, str(host), problem or "has no commit")
    return read_submodules(host, git, revision=revision)


def components(
    submodules: Sequence[Submodule], transport: Transport
) -> tuple[Component, ...]:
    """Return the component of each submodule, with its ``transport`` URL."""
    return tuple(
        Component(
            submodule.repository,
            submodule.revision,
            remote_url(submodule.repository, transport),
        )
        for submodule in submodules
    )


def select_existing(plan: IntegrationPlan) -> Selection:
    """Select the initialized submodule checkouts under ``repos/``.

    Each path is verified with
    :func:`opentlv_workspace.verification.verify`: it must be a checkout of
    the repository with ``HEAD`` at the pinned commit and no uncommitted
    changes or untracked files, whatever ``ignore`` setting applies in the
    host. Verification is read-only, so the checkouts keep their branch,
    index, work tree, and uncommitted changes, also when they fail it. A
    missing or uninitialized submodule is reported, never initialized.
    """
    directory = plan.host / REPOS_DIRECTORY
    return Selection(
        Scenario.EXISTING,
        directory,
        tuple(
            _select_existing(component, directory, plan.git)
            for component in plan.components
        ),
    )


@contextmanager
def remote_checkouts(
    plan: IntegrationPlan, *, base: Path | None = None
) -> Iterator[Selection]:
    """Check out every pinned commit into a new temporary directory.

    The directory is created in ``base``, or in the system temporary
    directory by default, and holds nothing else. Each component is
    checked out at ``<directory>/<repository directory>``, detached at its
    pinned commit, with ``origin`` set to its remote URL; a failure does not
    stop the components that follow it. The directory and everything in it
    are removed when the ``with`` block ends, also on failure, so the
    checkouts must not be used after it. If the directory cannot be
    removed, :class:`IntegrationError` names it. If the block raised, its
    exception is raised unchanged, with a note that names the directory if
    removal also failed.
    """
    try:
        created = tempfile.mkdtemp(prefix=TEMPORARY_PREFIX, dir=base)
    except OSError as error:
        location = None if base is None else str(base)
        raise IntegrationError(
            [
                Diagnostic(
                    TEMPORARY_SOURCE,
                    location,
                    f"cannot be created: {error.strerror or error}",
                )
            ]
        ) from None
    root = Path(created).resolve()
    try:
        yield Selection(
            Scenario.REMOTE,
            root,
            tuple(
                checkout_pinned(
                    component, root / component.repository.directory, plan.git
                )
                for component in plan.components
            ),
        )
    except BaseException as error:
        # The failure of the block stays the error that the caller sees. A
        # cleanup failure is added to it as a note instead of replacing it.
        try:
            remove_tree(root)
        except IntegrationError as cleanup:
            error.add_note(str(cleanup))
        raise
    remove_tree(root)


def checkout_pinned(component: Component, path: Path, git: Git) -> SelectedCheckout:
    """Check out the pinned commit of ``component`` into the new path ``path``.

    ``path`` must be absolute and must not exist. If anything exists at
    ``path``, including a link or a path that cannot be inspected, it is
    reported and no Git command runs, so an existing checkout is never
    changed. Only the pinned commit is fetched, without tags, and checked
    out detached, so no branch or other revision is involved. The result is
    then verified with the same contract as an existing checkout. Whatever is left
    at ``path`` after a failure is removed with the temporary directory, not
    here.
    """
    if not path.is_absolute():
        raise ValueError(f"the checkout path {path} is not absolute")
    if path_exists(path):
        return SelectedCheckout(
            component,
            path,
            "already exists and was not changed; the remote scenario checks "
            "out only into a new path in its temporary directory",
        )
    executable = git.executable
    revision = component.revision
    settings = (("core.hooksPath", str(path / ".git" / "hooks")), *_ISOLATION_CONFIG)
    # Every command also gets the settings on its command line, because
    # git init runs before the local configuration exists.
    options = [item for key, value in settings for item in ("-c", f"{key}={value}")]
    steps: list[tuple[Path, tuple[str, ...], float]] = [
        (
            path.parent,
            ("init", "--quiet", "--template=", str(path)),
            SETUP_TIMEOUT_SECONDS,
        ),
        *(
            (path, ("config", key, value), SETUP_TIMEOUT_SECONDS)
            for key, value in settings
        ),
        (path, ("remote", "add", ORIGIN, component.url), SETUP_TIMEOUT_SECONDS),
        (
            path,
            (
                "fetch",
                "--quiet",
                "--no-tags",
                "--no-recurse-submodules",
                "--depth=1",
                ORIGIN,
                revision,
            ),
            FETCH_TIMEOUT_SECONDS,
        ),
        (
            path,
            ("checkout", "--quiet", "--detach", revision),
            CHECKOUT_TIMEOUT_SECONDS,
        ),
    ]
    for directory, args, timeout in steps:
        name = args[0]
        try:
            result = run_bounded(
                executable, directory, *options, *args, timeout=timeout
            )
        except GitError as error:
            return SelectedCheckout(component, path, f"cannot be checked out: {error}")
        if result.returncode != 0:
            hint = _FETCH_HINT if name == "fetch" else ""
            return SelectedCheckout(
                component,
                path,
                f"cannot be checked out at {revision}: git {name} failed with "
                f"exit status {result.returncode}{hint}",
            )
    verified = verify(
        Target(component.repository, path, component.url), revision, executable
    )
    status = verified.status
    if status.state is not CheckoutState.EXISTING:
        return SelectedCheckout(
            component,
            path,
            f"was checked out at {revision} but failed verification: "
            f"{status.problem or 'the checkout does not exist'}",
            verified,
        )
    return SelectedCheckout(component, path, verification=verified)


def remove_tree(root: Path) -> None:
    """Remove the temporary directory ``root`` and everything in it.

    Read-only files, such as Git pack files on Windows, are made writable
    and removed. Links inside ``root`` are removed, never followed. If
    anything remains, :class:`IntegrationError` names ``root`` so that it can
    be removed by hand.
    """
    try:
        if sys.version_info >= (3, 12):
            shutil.rmtree(root, onexc=_remove_read_only)
        else:
            shutil.rmtree(root, onerror=_remove_read_only)
    except FileNotFoundError:
        return
    except OSError as error:
        raise IntegrationError(
            [
                Diagnostic(
                    TEMPORARY_SOURCE,
                    str(root),
                    f"cannot be removed: {error.strerror or error}; remove it by hand",
                )
            ]
        ) from None


_FETCH_HINT = (
    "; check that the remote can be reached without a prompt and that the "
    "pinned commit exists in the repository"
)


def _select_existing(
    component: Component, directory: Path, git: Git
) -> SelectedCheckout:
    path = directory / component.repository.directory
    verified = verify(
        Target(component.repository, path, component.url),
        component.revision,
        git.executable,
    )
    status = verified.status
    if status.state is CheckoutState.EXISTING:
        return SelectedCheckout(component, path, verification=verified)
    if status.state is CheckoutState.MISSING or _is_empty_directory(path):
        repository_path = component.repository.path
        problem = (
            "is not initialized; the existing scenario uses initialized "
            "submodules only and never initializes or changes one. Initialize "
            f"it with 'git submodule update --init -- {repository_path}', or "
            "use the remote scenario"
        )
    else:
        problem = status.problem or "cannot be used"
    return SelectedCheckout(component, path, problem, verified)


def _is_empty_directory(path: Path) -> bool:
    """Return whether ``path`` is a real, empty directory, as Git leaves an
    uninitialized submodule."""
    try:
        return path.is_dir() and not path.is_symlink() and not any(path.iterdir())
    except OSError:
        return False


def path_exists(path: Path) -> bool:
    """Return whether anything exists at ``path``, also a broken link.

    A path that cannot be inspected counts as existing, so it is never
    written to.
    """
    try:
        os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def _remove_read_only(
    function: Callable[[str], object], path: str, _error: object
) -> None:
    os.chmod(path, stat.S_IWRITE)
    function(path)
