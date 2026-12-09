# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Resolve what workspace bootstrap works on before it changes anything.

A plan names the host checkout, the parent directory that holds the managed
checkouts, the Git executable, the transport, and one target per inventory
entry. Building a plan reads only the inventory and runs only
``git --version``; it creates, modifies, and removes nothing.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from opentlv_workspace.diagnostics import Diagnostic
from opentlv_workspace.git import Git, GitError, discover_git
from opentlv_workspace.inventory import INVENTORY_FILE, Repository, read_inventory
from opentlv_workspace.remotes import Transport, remote_url

GIT_SOURCE = "git"
HOST_SOURCE = "host checkout"


@dataclass(frozen=True)
class Target:
    """A managed repository and where bootstrap expects its checkout."""

    repository: Repository
    path: Path
    url: str

    def diagnostic(self, problem: str | None) -> Diagnostic | None:
        """Return ``problem`` at this target as a diagnostic, or ``None``."""
        if problem is None:
            return None
        return Diagnostic(self.repository.identity, str(self.path), problem)


@dataclass(frozen=True)
class Plan:
    """The resolved inputs of a bootstrap run."""

    host: Path
    parent: Path
    transport: Transport
    git: Git
    targets: tuple[Target, ...]


class BootstrapError(Exception):
    """Raised by :func:`plan_bootstrap` with every problem it found."""

    def __init__(self, diagnostics: Sequence[Diagnostic]) -> None:
        self.diagnostics = tuple(diagnostics)
        super().__init__("\n".join(str(item) for item in self.diagnostics))


def plan_bootstrap(
    root: Path,
    transport: Transport,
    *,
    git: Path | None = None,
    search_path: str | None = None,
) -> Plan:
    """Resolve the bootstrap plan for the host checkout ``root``.

    Managed checkouts are resolved against the parent of ``root``, never
    against the current directory. ``git`` and ``search_path`` are passed
    to :func:`opentlv_workspace.git.discover_git`. Every check runs, and all
    problems are raised together in a :class:`BootstrapError`.
    """
    host = root.resolve()
    diagnostics: list[Diagnostic] = []

    parent = host.parent
    if parent == host:
        diagnostics.append(
            Diagnostic(
                HOST_SOURCE,
                str(host),
                "is a file system root; clone the workspace into a directory "
                "so that the managed checkouts can be placed next to it",
            )
        )

    inventory = read_inventory(
        host / INVENTORY_FILE, source=INVENTORY_FILE, host_directory=host.name
    )
    diagnostics.extend(inventory.diagnostics)

    found: Git | None = None
    try:
        found = discover_git(git, search_path=search_path)
    except GitError as error:
        diagnostics.append(Diagnostic(GIT_SOURCE, None, str(error)))

    if diagnostics or found is None:
        raise BootstrapError(diagnostics)
    targets = tuple(
        Target(
            repository, parent / repository.directory, remote_url(repository, transport)
        )
        for repository in inventory.repositories
    )
    return Plan(host, parent, transport, found, targets)
