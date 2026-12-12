# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from opentlv_workspace.submodules import (
    Repository,
    canonical_url,
    read_submodules,
    revision_problem,
)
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
    write_text,
)

SHA = "0123456789abcdef0123456789abcdef01234567"
OTHER = "89abcdef0123456789abcdef0123456789abcdef"


def section(path: str, *lines: str) -> str:
    return f'[submodule "{path}"]\n' + "".join(f"\t{line}\n" for line in lines)


def standard(path: str = "repos/opentlv", name: str = "opentlv") -> str:
    return section(
        path,
        f"path = {path}",
        f"url = https://github.com/OpenTLV/{name}.git",
        "ignore = all",
    )


@unittest.skipIf(SYSTEM_GIT is None, "Git is not installed")
class ReadSubmodulesTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        isolate_git(self, self.base)
        assert SYSTEM_GIT is not None
        self.git = SYSTEM_GIT

    def host(self, **options: object) -> Path:
        self.hosts = getattr(self, "hosts", 0) + 1
        parent = self.base / f"parent-{self.hosts}"
        return make_host(parent, **options)  # type: ignore[arg-type]

    def problems(self, root: Path, revision: str | None = None) -> list[str]:
        result = read_submodules(root, self.git, revision=revision)
        return [str(item) for item in result.diagnostics]

    def one(self, gitmodules: str, gitlinks: dict[str, str] | None = None) -> list[str]:
        root = self.host(
            gitmodules=gitmodules,
            gitlinks={"repos/opentlv": SHA} if gitlinks is None else gitlinks,
        )
        return self.problems(root)

    def test_repository_index_is_valid(self) -> None:
        result = read_submodules(REPOSITORY_ROOT, self.git)
        self.assertEqual([str(item) for item in result.diagnostics], [])
        self.assertTrue(result.submodules)
        for submodule in result.submodules:
            self.assertEqual(
                submodule.repository.path, f"repos/{submodule.repository.name}"
            )

    def test_valid_index_keeps_order_and_pins(self) -> None:
        result = read_submodules(self.host(), self.git)
        self.assertEqual(result.diagnostics, ())
        self.assertEqual(
            [(item.repository, item.revision) for item in result.submodules],
            [
                (Repository("github.com", "OpenTLV", ".github", ".github"), "1" * 40),
                (Repository("github.com", "OpenTLV", "opentlv", "opentlv"), "2" * 40),
            ],
        )

    def test_commit_is_read_instead_of_index_and_work_tree(self) -> None:
        root = self.host(revisions=(SHA, OTHER))
        revision = commit_all(root, "Add submodules")
        # Change the index and the work tree after the commit.
        set_gitlinks(root, {"repos/opentlv": "3" * 40})
        write_text(root / ".gitmodules", "not = [valid\n")
        result = read_submodules(root, self.git, revision=revision)
        self.assertEqual(result.diagnostics, ())
        self.assertEqual([item.revision for item in result.submodules], [SHA, OTHER])
        self.assertEqual(
            self.problems(root),
            [],
            "the index still has the committed .gitmodules",
        )
        self.assertEqual(
            [item.revision for item in read_submodules(root, self.git).submodules],
            [SHA, "3" * 40],
        )

    def test_uninitialized_submodules_need_no_work_tree(self) -> None:
        root = self.host()
        # Only the empty directories of uninitialized submodules exist.
        self.assertEqual(
            sorted(path.name for path in (root / "repos").iterdir()),
            [".github", "opentlv"],
        )
        self.assertFalse(any((root / "repos" / "opentlv").iterdir()))
        self.assertEqual(self.problems(root), [])

    def test_missing_gitmodules(self) -> None:
        root = self.host()
        run_git("rm", "--cached", "--quiet", ".gitmodules", cwd=root)
        self.assertEqual(
            self.problems(root),
            [".gitmodules: not found in the index; the workspace root must contain it"],
        )

    def test_missing_gitmodules_in_commit(self) -> None:
        root = self.host()
        run_git("rm", "--quiet", "--force", ".gitmodules", cwd=root)
        revision = commit_all(root, "Without .gitmodules")
        self.assertEqual(
            self.problems(root, revision),
            [
                f".gitmodules: not found in the commit {revision}; the workspace "
                "root must contain it"
            ],
        )

    def test_invalid_syntax(self) -> None:
        problems = self.one("[submodule\n")
        self.assertEqual(len(problems), 1)
        self.assertTrue(
            problems[0].startswith(
                ".gitmodules: is not valid Git configuration syntax"
            ),
            problems,
        )

    def test_unknown_section(self) -> None:
        text = standard() + "[core]\n\tbare = false\n"
        self.assertEqual(
            self.one(text),
            [
                ".gitmodules: core.bare: unknown section or key; the file contains "
                'only [submodule "<name>"] sections'
            ],
        )

    def test_includes_are_not_followed(self) -> None:
        text = standard() + "[include]\n\tpath = other\n"
        self.assertEqual(len(self.one(text)), 1)

    def test_unknown_and_missing_keys(self) -> None:
        text = section(
            "repos/opentlv",
            "path = repos/opentlv",
            "url = https://github.com/OpenTLV/opentlv.git",
            "branch = main",
        )
        self.assertEqual(
            self.one(text),
            [
                ".gitmodules: submodule 'repos/opentlv': branch: unknown key; an "
                "entry has only path, url, ignore",
                ".gitmodules: submodule 'repos/opentlv': missing required key 'ignore'",
            ],
        )

    def test_key_set_twice(self) -> None:
        text = standard() + section("repos/opentlv", "ignore = all")
        self.assertEqual(
            self.one(text),
            [".gitmodules: submodule 'repos/opentlv': ignore: is set more than once"],
        )

    def test_ignore_must_be_all(self) -> None:
        for value in ("none", "dirty", "untracked", "All"):
            with self.subTest(value=value):
                text = standard().replace("ignore = all", f"ignore = {value}")
                self.assertEqual(
                    self.one(text),
                    [
                        ".gitmodules: submodule 'repos/opentlv': ignore: is "
                        f"{value!r}; every submodule sets ignore = all"
                    ],
                )

    def test_path_must_be_directly_under_repos(self) -> None:
        for path in (
            "opentlv",
            "repos/a/opentlv",
            "repos/",
            "../opentlv",
            "Repos/opentlv",
        ):
            with self.subTest(path=path):
                text = section(
                    path,
                    f"path = {path}",
                    "url = https://github.com/OpenTLV/opentlv.git",
                    "ignore = all",
                )
                self.assertEqual(
                    self.one(text, {}),
                    [
                        f".gitmodules: submodule {path!r}: path: {path!r} must be "
                        "repos/<name>, a directory directly under repos/"
                    ],
                )

    def test_path_must_be_a_valid_directory(self) -> None:
        text = section(
            "repos/CON",
            "path = repos/CON",
            "url = https://github.com/OpenTLV/CON.git",
            "ignore = all",
        )
        self.assertEqual(
            self.one(text, {}),
            [
                ".gitmodules: submodule 'repos/CON': path: 'repos/CON': the "
                "directory is a Windows reserved device name"
            ],
        )

    def test_name_must_equal_path(self) -> None:
        text = standard().replace('[submodule "repos/opentlv"]', '[submodule "core"]')
        self.assertEqual(
            self.one(text),
            [
                ".gitmodules: submodule 'core': the submodule name must equal its "
                "path 'repos/opentlv'"
            ],
        )

    def test_url_must_be_canonical(self) -> None:
        for url in (
            "git@github.com:OpenTLV/opentlv.git",
            "ssh://git@github.com/OpenTLV/opentlv.git",
            "http://github.com/OpenTLV/opentlv.git",
            "https://github.com/OpenTLV/opentlv",
            "https://github.com/OpenTLV/opentlv.git/",
            "https://token@github.com/OpenTLV/opentlv.git",
            "https://github.com:443/OpenTLV/opentlv.git",
            "https://github.com/OpenTLV/sub/opentlv.git",
            "../opentlv.git",
        ):
            with self.subTest(url=url):
                text = standard().replace("https://github.com/OpenTLV/opentlv.git", url)
                problems = self.one(text)
                self.assertEqual(len(problems), 1, problems)
                self.assertTrue(
                    problems[0].startswith(
                        f".gitmodules: submodule 'repos/opentlv': url: {url!r} "
                    ),
                    problems,
                )

    def test_path_must_use_repository_name(self) -> None:
        text = standard(path="repos/core", name="opentlv")
        self.assertEqual(
            self.one(text, {"repos/core": SHA}),
            [
                ".gitmodules: submodule 'repos/core': path: 'repos/core' must use "
                "the repository name: repos/opentlv"
            ],
        )

    def test_workspace_repository_is_never_a_submodule(self) -> None:
        text = standard("repos/opentlv-workspace", "opentlv-workspace")
        self.assertEqual(
            self.one(text, {"repos/opentlv-workspace": SHA}),
            [
                ".gitmodules: submodule 'repos/opentlv-workspace': identifies the "
                "workspace repository github.com/OpenTLV/opentlv-workspace, which "
                "is never a managed repository"
            ],
        )

    def test_duplicate_repository_in_another_case(self) -> None:
        text = standard("repos/opentlv", "opentlv") + standard(
            "repos/OpenTLV", "OpenTLV"
        )
        problems = self.one(text, {"repos/opentlv": SHA, "repos/OpenTLV": OTHER})
        self.assertIn(
            ".gitmodules: submodule 'repos/OpenTLV': duplicates the repository of "
            "'repos/opentlv'; identities are compared case-insensitively",
            problems,
        )
        self.assertIn(
            ".gitmodules: submodule 'repos/OpenTLV': collides with the path "
            "'repos/opentlv'; paths are compared case-insensitively",
            problems,
        )

    def test_entries_must_be_sorted_by_path(self) -> None:
        entries = list(reversed(VALID_ENTRIES))
        root = self.host(
            entries=entries,
            gitmodules=gitmodules_text(entries),
            revisions=VALID_REVISIONS,
        )
        self.assertEqual(
            self.problems(root),
            [
                ".gitmodules: submodule 'repos/.github': is out of order; sort "
                "entries by path, ignoring case: repos/.github, repos/opentlv"
            ],
        )

    def test_empty_gitmodules(self) -> None:
        self.assertEqual(
            self.one("# no submodules\n", {}),
            [".gitmodules: lists no submodule; the workspace manages at least one"],
        )

    def test_entry_without_gitlink(self) -> None:
        self.assertEqual(
            self.one(standard(), {}),
            [
                "Gitlinks: repos/opentlv: has no Gitlink; .gitmodules lists it, so "
                "stage the submodule commit with 'git add --force -- repos/opentlv'"
            ],
        )

    def test_gitlink_without_entry(self) -> None:
        self.assertEqual(
            self.one(standard(), {"repos/opentlv": SHA, "repos/extra": OTHER}),
            [
                "Gitlinks: repos/extra: is a Gitlink without an entry in "
                ".gitmodules; add the submodule properly or remove the Gitlink"
            ],
        )

    def test_gitlink_outside_repos_is_reported(self) -> None:
        self.assertEqual(
            self.one(standard(), {"repos/opentlv": SHA, "vendor/lib": OTHER}),
            [
                "Gitlinks: vendor/lib: is a Gitlink without an entry in "
                ".gitmodules; add the submodule properly or remove the Gitlink"
            ],
        )

    def test_submodule_result_skips_invalid_entries(self) -> None:
        entries = [*VALID_ENTRIES, entry(name="tools", directory="tools")]
        text = gitmodules_text(entries).replace(
            "https://github.com/OpenTLV/tools.git", "git@github.com:OpenTLV/tools.git"
        )
        root = self.host(
            entries=entries, gitmodules=text, revisions=(*VALID_REVISIONS, SHA)
        )
        result = read_submodules(root, self.git)
        self.assertEqual(len(result.diagnostics), 1)
        self.assertFalse(result.valid)
        self.assertEqual(
            [item.repository.name for item in result.submodules], [".github", "opentlv"]
        )

    def test_unresolved_merge_conflict(self) -> None:
        root = self.host(revisions=(SHA, OTHER))
        commit_all(root, "Base")
        run_git("checkout", "--quiet", "-b", "other", cwd=root)
        set_gitlinks(root, {"repos/opentlv": "3" * 40})
        commit_all(root, "Other")
        run_git("checkout", "--quiet", "main", cwd=root)
        set_gitlinks(root, {"repos/opentlv": "4" * 40})
        commit_all(root, "Main")
        with self.assertRaises(AssertionError):
            # The merge stops with a conflict, so the fixture command fails.
            run_git(
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "merge",
                "--quiet",
                "--no-edit",
                "other",
                cwd=root,
            )
        self.assertIn(
            "Gitlinks: repos/opentlv: has an unresolved merge conflict; "
            "resolve it first",
            self.problems(root),
        )


class CanonicalUrlTest(unittest.TestCase):
    def test_canonical_url(self) -> None:
        repository = Repository("github.com", "OpenTLV", ".github", ".github")
        self.assertEqual(
            canonical_url(repository), "https://github.com/OpenTLV/.github.git"
        )
        self.assertEqual(repository.path, "repos/.github")


class RevisionTest(unittest.TestCase):
    def test_full_lowercase_sha_is_accepted(self) -> None:
        for value in (SHA, "a" * 40, "db813248c730dd29b217ad90d6a85a562ed98cd6"):
            with self.subTest(value=value):
                self.assertIsNone(revision_problem(value))

    def test_mutable_refs_are_rejected(self) -> None:
        for value in (
            "main",
            "HEAD",
            "refs/heads/main",
            "refs/tags/v1.0.0",
            "origin/main",
            "v1.0.0",
            "HEAD~1",
            f"{SHA}^",
            "main@{1}",
            "release-2026.12",
        ):
            with self.subTest(value=value):
                problem = revision_problem(value)
                self.assertIsNotNone(problem)
                self.assertIn(
                    "ref or revision expression, which can move", problem or ""
                )

    def test_abbreviated_sha_is_rejected(self) -> None:
        self.assertEqual(
            revision_problem(SHA[:7]),
            "is an abbreviated commit SHA of 7 digits; write all 40 hexadecimal digits",
        )
        self.assertIn("39 digits", revision_problem(SHA[:39]) or "")

    def test_too_long_sha_is_rejected(self) -> None:
        for value in (SHA + "8", "a" * 64):
            with self.subTest(value=value):
                problem = revision_problem(value) or ""
                self.assertIn(f"has {len(value)} hexadecimal digits", problem)

    def test_uppercase_sha_is_rejected(self) -> None:
        self.assertEqual(revision_problem(SHA.upper()), "must be written in lowercase")

    def test_null_sha_is_rejected(self) -> None:
        self.assertEqual(
            revision_problem("0" * 40), "is the null object ID, not a commit"
        )

    def test_malformed_values_are_rejected(self) -> None:
        for value in (f" {SHA}", f"{SHA}\n", f"sha1:{SHA}", "main branch", "ünïcode"):
            with self.subTest(value=value):
                self.assertEqual(
                    revision_problem(value),
                    "is not a commit SHA; write the full 40-digit lowercase "
                    "hexadecimal SHA",
                )


if __name__ == "__main__":
    unittest.main()
