# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Derive remote URLs for managed repositories.

The inventory records transport-independent identities. The remote URL for
each transport is defined in the "Repository identity" section of
docs/inventory.md.
"""

from __future__ import annotations

from enum import StrEnum

from opentlv_workspace.inventory import Repository


class Transport(StrEnum):
    """A Git transport that bootstrap can use to reach a managed repository."""

    HTTPS = "https"
    SSH = "ssh"


DEFAULT_TRANSPORT = Transport.HTTPS


def remote_url(repository: Repository, transport: Transport) -> str:
    """Return the remote URL of ``repository`` for ``transport``."""
    path = f"{repository.owner}/{repository.name}.git"
    if transport is Transport.HTTPS:
        return f"https://{repository.host}/{path}"
    if transport is Transport.SSH:
        return f"git@{repository.host}:{path}"
    raise ValueError(f"unsupported transport {transport!r}")
