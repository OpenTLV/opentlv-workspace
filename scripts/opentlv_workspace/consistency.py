# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Check the submodule layout and the editor workspace of a workspace checkout."""

from __future__ import annotations

from pathlib import Path

from opentlv_workspace.diagnostics import Diagnostic
from opentlv_workspace.editor import WORKSPACE_FILE, check_editor_workspace
from opentlv_workspace.submodules import read_submodules


def check_workspace(
    root: Path, git: Path, *, revision: str | None = None
) -> list[Diagnostic]:
    """Check ``.gitmodules``, the Gitlinks, and the editor workspace of ``root``.

    The submodules are read from the index, or from the commit ``revision``
    if it is given; see :func:`opentlv_workspace.submodules.read_submodules`.
    The editor workspace file is read from the work tree. Submodules do not
    need to be initialized, and no network access is used.
    """
    root = root.resolve()
    submodules = read_submodules(root, git, revision=revision)
    repositories = submodules.repositories if submodules.valid else None
    diagnostics = list(submodules.diagnostics)
    diagnostics.extend(
        check_editor_workspace(
            root / WORKSPACE_FILE, repositories, source=WORKSPACE_FILE
        )
    )
    if repositories is None:
        diagnostics.append(
            Diagnostic(
                WORKSPACE_FILE,
                None,
                "roots not compared with the submodules until they are valid",
            )
        )
    return diagnostics
