# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Read and validate the integration manifest.

The manifest pins each managed repository of the inventory to a reviewed
commit. The format and rules are defined in docs/integration.md. As with
the inventory, validation collects every problem it finds instead of
stopping at the first one.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

from opentlv_workspace.diagnostics import Diagnostic
from opentlv_workspace.inventory import (
    HOST_IDENTITY,
    INVENTORY_FILE,
    TOP_LEVEL_KEYS,
    Report,
    Repository,
    RepositoryIdentity,
    check_entry,
    check_keys,
    check_version,
    entry_location,
    entry_tables,
    host_problem,
    name_problem,
    owner_problem,
    read_toml,
)

MANIFEST_FILE = "integration.toml"
SUPPORTED_VERSION = 1

ENTRY_KEYS = ("host", "owner", "name", "revision")

_FULL_SHA = re.compile(r"[0-9a-f]{40}")
_HEX = re.compile(r"[0-9A-Fa-f]+")
_NULL_SHA = "0" * 40
# Characters of ref names and revision expressions such as main, v1.0.0,
# refs/heads/main, origin/main, HEAD~1, or main@{1}.
_REF_LIKE = re.compile(r"[A-Za-z0-9._/@{}^~+-]+")


@dataclass(frozen=True)
class Pin(RepositoryIdentity):
    """A manifest entry: a managed repository and its pinned commit."""

    revision: str


@dataclass(frozen=True)
class ManifestResult:
    """The outcome of reading a manifest.

    ``pins`` holds the well-formed entries in manifest order. It is complete
    and matches the inventory only if ``diagnostics`` is empty.
    """

    pins: tuple[Pin, ...]
    diagnostics: tuple[Diagnostic, ...]

    @property
    def valid(self) -> bool:
        return not self.diagnostics


def read_manifest(
    path: Path,
    inventory: Sequence[Repository] | None,
    *,
    source: str | None = None,
) -> ManifestResult:
    """Read and validate the manifest file at ``path``.

    ``inventory`` holds the entries of a valid inventory, which the pins
    must match exactly. With ``None``, only the manifest's own rules are
    checked. ``source`` is the file name used in diagnostics and defaults
    to ``path``.
    """
    source = str(path) if source is None else source
    data, problem = read_toml(path, "manifest")
    if data is None:
        return ManifestResult((), (Diagnostic(source, None, problem),))
    return validate_manifest(data, inventory, source=source)


def validate_manifest(
    data: Mapping[str, object],
    inventory: Sequence[Repository] | None,
    *,
    source: str = MANIFEST_FILE,
) -> ManifestResult:
    """Validate parsed manifest data against the rules in docs/integration.md."""
    diagnostics: list[Diagnostic] = []

    def report(location: str | None, message: str) -> None:
        diagnostics.append(Diagnostic(source, location, message))

    check_keys(data, TOP_LEVEL_KEYS, None, report)
    if not check_version(data, SUPPORTED_VERSION, report):
        return ManifestResult((), tuple(diagnostics))

    # Each well-formed pin with its 1-based position in the file, so that
    # diagnostics name the entry as written even when earlier ones are
    # malformed.
    numbered: list[tuple[int, Pin]] = []
    entries = entry_tables(data, report)
    for index, entry in enumerate(entries or (), start=1):
        values = check_entry(entry, index, ENTRY_KEYS, _FIELD_CHECKS, report)
        if values is not None:
            numbered.append((index, Pin(**values)))

    if inventory is not None:
        complete = entries is not None and len(numbered) == len(entries)
        _check_membership(numbered, inventory, report, complete=complete)
    pins = tuple(pin for _, pin in numbered)
    return ManifestResult(pins, tuple(diagnostics))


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
            "can move; pin the full 40-digit commit SHA that was reviewed"
        )
    return "is not a commit SHA; write the full 40-digit lowercase hexadecimal SHA"


_FIELD_CHECKS: dict[str, Callable[[str], str | None]] = {
    "host": host_problem,
    "owner": owner_problem,
    "name": name_problem,
    "revision": revision_problem,
}


def _check_membership(
    numbered: Sequence[tuple[int, Pin]],
    inventory: Sequence[Repository],
    report: Report,
    *,
    complete: bool,
) -> None:
    """Check that the pins name every inventory entry once, as written there.

    ``numbered`` holds each well-formed pin with its 1-based entry number in
    the file. Missing pins and the order are reported only if every entry is
    well-formed (``complete``), because a malformed entry may be the one
    that looks missing.
    """
    positions = {
        repository.identity_key: position
        for position, repository in enumerate(inventory)
    }
    seen: dict[str, int] = {}
    order: list[tuple[int, int, Pin]] = []
    for index, pin in numbered:
        location = entry_location(index, pin)
        first = seen.setdefault(pin.identity_key, index)
        if first != index:
            report(
                location,
                f"duplicates the pin of entry {first}; pin each repository once, "
                "identities are compared case-insensitively",
            )
            continue
        if pin.identity_key == HOST_IDENTITY.lower():
            report(
                location,
                f"identifies the host repository {HOST_IDENTITY}; the workspace "
                "revision is recorded when integration runs and is never pinned",
            )
            continue
        position = positions.get(pin.identity_key)
        if position is None:
            report(
                location,
                f"is not a managed repository in {INVENTORY_FILE}; "
                "pin only repositories that the inventory lists",
            )
            continue
        expected = inventory[position].identity
        if pin.identity != expected:
            report(
                location,
                f"must be written as in {INVENTORY_FILE}: {expected}",
            )
        order.append((position, index, pin))

    if not complete:
        return
    for repository in inventory:
        if repository.identity_key not in seen:
            report(
                "repositories",
                f"missing a pin for {repository.identity}; every repository in "
                f"{INVENTORY_FILE} needs exactly one reviewed revision",
            )
    for (previous, _, _), (position, index, pin) in pairwise(order):
        if position < previous:
            expected_order = ", ".join(item.identity for item in inventory)
            report(
                entry_location(index, pin),
                f"is out of order; list pins in the order of {INVENTORY_FILE}: "
                f"{expected_order}",
            )
            return
