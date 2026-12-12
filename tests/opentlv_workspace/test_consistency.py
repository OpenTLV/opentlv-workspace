# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from opentlv_workspace.consistency import check_workspace
from tests.support import (
    REPOSITORY_ROOT,
    SYSTEM_GIT,
    VALID_ENTRIES,
    VALID_REVISIONS,
    commit_all,
    entry,
    gitmodules_text,
    isolate_git,
    make_host,
    run_git,
    set_gitlinks,
    workspace_text,
    write_text,
)

NOT_COMPARED = (
    "opentlv.code-workspace: roots not compared with the submodules until they "
    "are valid"
)
SHA = "0123456789abcdef0123456789abcdef01234567"


@unittest.skipIf(SYSTEM_GIT is None, "Git is not installed")
class CheckWorkspaceTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        isolate_git(self, self.base)
        assert SYSTEM_GIT is not None
        self.git = SYSTEM_GIT

    def problems(self, root: Path, revision: str | None = None) -> list[str]:
        return [
            str(diagnostic)
            for diagnostic in check_workspace(root, self.git, revision=revision)
        ]

    def test_repository_checkout_is_consistent(self) -> None:
        self.assertEqual(self.problems(REPOSITORY_ROOT), [])

    def test_uninitialized_submodules_are_not_required(self) -> None:
        root = make_host(self.base / "parent")
        self.assertEqual(self.problems(root), [])

    def test_host_under_another_directory_name(self) -> None:
        root = make_host(self.base / "a" / "b", name="my workspace")
        self.assertEqual(self.problems(root), [])

    def test_submodule_without_editor_root(self) -> None:
        entries = [*VALID_ENTRIES, entry(name="tools", directory="tools")]
        root = make_host(
            self.base / "parent",
            entries=entries,
            revisions=(*VALID_REVISIONS, SHA),
            workspace=workspace_text(VALID_ENTRIES),
        )
        self.assertEqual(
            self.problems(root),
            [
                "opentlv.code-workspace: folders: missing the managed root "
                "{'name': 'tools', 'path': 'repos/tools'}"
            ],
        )

    def test_editor_root_without_submodule(self) -> None:
        entries = [*VALID_ENTRIES, entry(name="tools", directory="tools")]
        root = make_host(self.base / "parent", workspace=workspace_text(entries))
        self.assertEqual(
            self.problems(root),
            [
                "opentlv.code-workspace: folders: root 4 (repos/tools): is not a "
                "managed submodule; add the submodule first, or remove the root"
            ],
        )

    def test_invalid_submodules_skip_root_comparison(self) -> None:
        text = gitmodules_text(VALID_ENTRIES).replace("ignore = all", "ignore = none")
        root = make_host(self.base / "parent", gitmodules=text)
        problems = self.problems(root)
        self.assertEqual(problems[-1], NOT_COMPARED)
        self.assertEqual(len(problems), 3, problems)

    def test_missing_workspace_file(self) -> None:
        root = make_host(self.base / "parent")
        revision = commit_all(root, "Add submodules")
        run_git("rm", "--cached", "--quiet", "opentlv.code-workspace", cwd=root)
        self.assertEqual(
            self.problems(root),
            [
                "opentlv.code-workspace: not found in the index; the workspace "
                "file must exist at the repository root"
            ],
        )
        (root / "opentlv.code-workspace").unlink()
        commit_all(root, "Remove the workspace file")
        head = run_git("rev-parse", "HEAD", cwd=root).strip()
        self.assertEqual(
            self.problems(root, head),
            [
                f"opentlv.code-workspace: not found in the commit {head}; the "
                "workspace file must exist at the repository root"
            ],
        )
        self.assertEqual(self.problems(root, revision), [])

    def test_workspace_file_is_read_from_the_same_source(self) -> None:
        root = make_host(self.base / "parent")
        revision = commit_all(root, "Add submodules")
        workspace = root / "opentlv.code-workspace"
        missing_host = (
            "opentlv.code-workspace: folders: missing the host root "
            "{'name': 'opentlv-workspace', 'path': '.'}"
        )
        # An unstaged change is not part of the next commit.
        write_text(workspace, '{"folders": []}\n')
        self.assertEqual(self.problems(root), [])
        # Staged, it is; the commit is still checked as committed.
        run_git("add", "opentlv.code-workspace", cwd=root)
        self.assertIn(missing_host, self.problems(root))
        self.assertEqual(self.problems(root, revision), [])
        # A committed change is found in that commit whatever the work tree holds.
        changed = commit_all(root, "Empty the editor workspace")
        write_text(workspace, workspace_text(VALID_ENTRIES))
        self.assertIn(missing_host, self.problems(root, changed))

    def test_workspace_file_that_is_not_utf8(self) -> None:
        root = make_host(self.base / "parent")
        (root / "opentlv.code-workspace").write_bytes(b'{"folders": "\xff"}\n')
        run_git("add", "opentlv.code-workspace", cwd=root)
        self.assertEqual(
            self.problems(root),
            ["opentlv.code-workspace: is not valid UTF-8; save the file as UTF-8"],
        )

    def test_index_is_checked_not_head(self) -> None:
        root = make_host(self.base / "parent")
        revision = commit_all(root, "Add submodules")
        set_gitlinks(root, {"repos/tools": SHA})
        self.assertEqual(
            self.problems(root),
            [
                "Gitlinks: repos/tools: is a Gitlink without an entry in "
                ".gitmodules; add the submodule properly or remove the Gitlink",
                NOT_COMPARED,
            ],
        )
        self.assertEqual(self.problems(root, revision), [])

    def test_staged_gitmodules_change_is_checked(self) -> None:
        root = make_host(self.base / "parent")
        commit_all(root, "Add submodules")
        text = gitmodules_text(VALID_ENTRIES).replace(
            "https://github.com/OpenTLV/opentlv.git", "https://example.com/x/y.git"
        )
        write_text(root / ".gitmodules", text)
        # Unstaged, the change is not seen; staged, it is.
        self.assertEqual(self.problems(root), [])
        set_gitlinks(root, {})
        commit_all(root, "Change the URL")
        self.assertNotEqual(self.problems(root), [])


if __name__ == "__main__":
    unittest.main()
