# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Select the checkouts that pinned integration uses.

Pinned integration uses one checkout of each managed repository in the
inventory, at the revision pinned in the integration manifest, and of no
other repository. Two scenarios select them. The rules are defined in the
"Checkout scenarios" section of docs/integration.md.

- Sibling: the existing checkouts next to the host checkout, where
  bootstrap places them. They are never fetched, reset, checked out, or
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

from opentlv_workspace.bootstrap import GIT_SOURCE, Target
from opentlv_workspace.checkouts import ORIGIN, CheckoutState
from opentlv_workspace.diagnostics import Diagnostic
from opentlv_workspace.git import (
    QUERY_TIMEOUT_SECONDS,
    Git,
    GitError,
    discover_git,
    run_bounded,
)
from opentlv_workspace.inventory import INVENTORY_FILE, Repository, read_inventory
from opentlv_workspace.manifest import MANIFEST_FILE, Pin, read_manifest
from opentlv_workspace.remotes import DEFAULT_TRANSPORT, Transport, remote_url
from opentlv_workspace.verification import Verification, verify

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

    SIBLING = "sibling"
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

    ``components`` holds one entry per inventory entry, in inventory order.
    """

    host: Path
    transport: Transport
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
    """The checkouts of one scenario, one per component, in inventory order.

    ``directory`` holds every checkout, each in the subdirectory named by
    its inventory ``directory``: the parent of the host checkout for the
    sibling scenario, or the temporary directory for the remote scenario.
    """

    scenario: Scenario
    directory: Path
    checkouts: tuple[SelectedCheckout, ...]

    @property
    def valid(self) -> bool:
        """Whether every checkout can be used."""
        return all(checkout.problem is None for checkout in self.checkouts)

    @property
    def diagnostics(self) -> tuple[Diagnostic, ...]:
        """The problems of the unusable checkouts, in inventory order."""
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

    The inventory and the manifest are read from ``root`` and must both be
    valid. ``git`` and ``search_path`` are passed to
    :func:`opentlv_workspace.git.discover_git`. Building a plan creates,
    modifies, and removes nothing. Every check runs, and all problems are
    raised together in an :class:`IntegrationError`.
    """
    host = root.resolve()
    inventory = read_inventory(
        host / INVENTORY_FILE, source=INVENTORY_FILE, host_directory=host.name
    )
    diagnostics = list(inventory.diagnostics)
    manifest = read_manifest(
        host / MANIFEST_FILE,
        inventory.repositories if inventory.valid else None,
        source=MANIFEST_FILE,
    )
    diagnostics.extend(manifest.diagnostics)

    found: Git | None = None
    try:
        found = discover_git(git, search_path=search_path)
    except GitError as error:
        diagnostics.append(Diagnostic(GIT_SOURCE, None, str(error)))

    if diagnostics or found is None:
        raise IntegrationError(diagnostics)
    components = pair_pins(inventory.repositories, manifest.pins, transport)
    return IntegrationPlan(host, transport, found, components)


def pair_pins(
    inventory: Sequence[Repository], pins: Sequence[Pin], transport: Transport
) -> tuple[Component, ...]:
    """Pair each inventory entry with its pin, in inventory order.

    ``pins`` must come from a manifest that is valid for ``inventory``, so
    each entry has exactly one pin at the same position. Anything else is a
    programming error and raises :class:`ValueError`.
    """
    if len(pins) != len(inventory) or any(
        pin.identity != repository.identity
        for repository, pin in zip(inventory, pins, strict=False)
    ):
        raise ValueError(
            "the pins do not match the inventory; validate the manifest first"
        )
    return tuple(
        Component(repository, pin.revision, remote_url(repository, transport))
        for repository, pin in zip(inventory, pins, strict=True)
    )


def select_siblings(plan: IntegrationPlan) -> Selection:
    """Select the existing checkouts next to the host checkout.

    Each path is verified with
    :func:`opentlv_workspace.verification.verify`: it must be an
    existing checkout of the repository, as bootstrap defines it, with
    ``HEAD`` at the pinned commit and no uncommitted changes or untracked
    files. Verification is read-only, so the checkouts keep their branch,
    index, work tree, and uncommitted changes, also when they fail it. A
    missing checkout is reported, never cloned.
    """
    parent = plan.host.parent
    return Selection(
        Scenario.SIBLING,
        parent,
        tuple(
            _select_sibling(component, parent, plan.git)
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
    checked out at ``<directory>/<inventory directory>``, detached at its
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
    then verified with the same contract as a sibling checkout. Whatever is left
    at ``path`` after a failure is removed with the temporary directory, not
    here.
    """
    if not path.is_absolute():
        raise ValueError(f"the checkout path {path} is not absolute")
    if path_exists(path):
        return _unusable(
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
            return _unusable(component, path, f"cannot be checked out: {error}")
        if result.returncode != 0:
            hint = _FETCH_HINT if name == "fetch" else ""
            return _unusable(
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


def _select_sibling(component: Component, parent: Path, git: Git) -> SelectedCheckout:
    path = parent / component.repository.directory
    verified = verify(
        Target(component.repository, path, component.url),
        component.revision,
        git.executable,
    )
    status = verified.status
    if status.state is CheckoutState.EXISTING:
        return SelectedCheckout(component, path, verification=verified)
    if status.state is CheckoutState.MISSING:
        problem = (
            "is missing; the sibling scenario uses existing checkouts only and "
            "never clones one. Create it with scripts/bootstrap.py, or use the "
            "remote scenario"
        )
    else:
        problem = status.problem or "cannot be used"
    return SelectedCheckout(component, path, problem, verified)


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


def _unusable(component: Component, path: Path, problem: str) -> SelectedCheckout:
    return SelectedCheckout(component, path, problem)
