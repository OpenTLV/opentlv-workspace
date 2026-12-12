# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Check the submodule layout and the editor workspace of a workspace checkout."""

from __future__ import annotations

from pathlib import Path

from opentlv_workspace.diagnostics import Diagnostic
from opentlv_workspace.editor import WORKSPACE_FILE, check_editor_text
from opentlv_workspace.git import GitError, query_git
from opentlv_workspace.submodules import READ_OPTIONS, read_submodules

# Git replaces bytes that are not UTF-8 with this character when it decodes
# the output of a command.
_REPLACEMENT = "\ufffd"


def check_workspace(
    root: Path, git: Path, *, revision: str | None = None
) -> list[Diagnostic]:
    """Check ``.gitmodules``, the Gitlinks, and the editor workspace of ``root``.

    All three are read from the same Git objects: from the index, as the
    next commit will record them, or from the commit ``revision`` if it is
    given; see :func:`opentlv_workspace.submodules.read_submodules`. The
    work tree is never read, so the result describes exactly that commit.
    Submodules do not need to be initialized, and no network access is used.
    """
    root = root.resolve()
    submodules = read_submodules(root, git, revision=revision)
    repositories = submodules.repositories if submodules.valid else None
    diagnostics = list(submodules.diagnostics)
    text, problem = read_workspace_file(root, git, revision=revision)
    if text is None:
        diagnostics.append(Diagnostic(WORKSPACE_FILE, None, problem))
    else:
        diagnostics.extend(check_editor_text(text, repositories, source=WORKSPACE_FILE))
    if repositories is None:
        diagnostics.append(
            Diagnostic(
                WORKSPACE_FILE,
                None,
                "roots not compared with the submodules until they are valid",
            )
        )
    return diagnostics


def read_workspace_file(
    root: Path, git: Path, *, revision: str | None = None
) -> tuple[str | None, str]:
    """Return the editor workspace of the index or of ``revision``, or why not.

    The result is the UTF-8 text of the file and an empty string, or
    ``None`` and a description of the problem.
    """
    blob = f"{revision}:{WORKSPACE_FILE}" if revision else f":{WORKSPACE_FILE}"
    where = f"the commit {revision}" if revision else "the index"
    try:
        kind = query_git(git, root, "cat-file", "-t", blob, options=READ_OPTIONS)
        if kind.returncode != 0 or kind.stdout.strip() != "blob":
            return (
                None,
                f"not found in {where}; the workspace file must exist at the "
                "repository root",
            )
        content = query_git(git, root, "cat-file", "blob", blob, options=READ_OPTIONS)
    except GitError as error:
        return None, f"cannot be read: {error}"
    if content.returncode != 0:
        return (
            None,
            f"cannot be read: git cat-file failed with exit status "
            f"{content.returncode}",
        )
    if _REPLACEMENT in content.stdout:
        return None, "is not valid UTF-8; save the file as UTF-8"
    return content.stdout, ""
