# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Run scripts/bootstrap.py as a contributor would."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.support import (
    REPOSITORY_ROOT,
    SYSTEM_GIT,
    VALID_ENTRIES,
    copy_scripts,
    inventory_text,
    isolate_git,
    make_checkout,
    make_host,
    make_remote,
    run_git,
    snapshot,
    tree,
    write_text,
)

SCRIPT = REPOSITORY_ROOT / "scripts" / "bootstrap.py"


def run(
    *args: str, cwd: Path, path: str | None = None
) -> subprocess.CompletedProcess[str]:
    # The script inherits the Git isolation of the calling test.
    env = dict(os.environ)
    if path is not None:
        env["PATH"] = path
    # -B keeps Python from writing bytecode caches, so the file tree before
    # and after a run shows only changes that the script itself makes.
    return subprocess.run(
        [sys.executable, "-B", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        encoding="utf-8",
        check=False,
    )


class BootstrapScriptTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        fixtures = base / "fixtures"
        fixtures.mkdir()
        isolate_git(self, fixtures)
        self.parent = base / "parent"
        self.parent.mkdir()

    def assertUnchanged(self, before: list[str]) -> None:
        self.assertEqual(tree(self.parent), before)

    @unittest.skipIf(SYSTEM_GIT is None, "Git is not installed")
    def test_relocated_host_from_another_directory(self) -> None:
        # A copy of the scripts in a host under another name resolves the
        # siblings of that copy, wherever the command runs from.
        assert SYSTEM_GIT is not None
        root = make_host(self.parent / "nested", name="relocated-host")
        script = copy_scripts(root) / "bootstrap.py"
        elsewhere = self.parent / "elsewhere"
        elsewhere.mkdir()
        before = tree(self.parent)

        result = run(
            str(script),
            "--dry-run",
            "--transport",
            "ssh",
            cwd=elsewhere,
            path=str(SYSTEM_GIT.parent),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        nested = self.parent / "nested"
        lines = result.stdout.splitlines()
        self.assertEqual(lines[0], f"Host checkout: {root}")
        self.assertEqual(lines[1], f"Parent directory: {nested}")
        self.assertTrue(lines[2].startswith(f"Git: {SYSTEM_GIT.parent}"), lines[2])
        self.assertEqual(
            lines[3:],
            [
                "Transport: ssh",
                "Managed repositories:",
                "  github.com/OpenTLV/.github",
                f"    checkout: {nested / '.github'}",
                "    remote:   git@github.com:OpenTLV/.github.git",
                "    status:   missing",
                "  github.com/OpenTLV/opentlv",
                f"    checkout: {nested / 'opentlv'}",
                "    remote:   git@github.com:OpenTLV/opentlv.git",
                "    status:   missing",
                "Resolved 2 managed repositories: 0 existing, 2 missing, "
                "0 conflicting; no files were changed.",
            ],
        )
        self.assertUnchanged(before)

    @unittest.skipIf(SYSTEM_GIT is None, "Git is not installed")
    def test_repository_inventory_with_default_transport(self) -> None:
        # The inventory of this checkout is copied into a temporary host, so
        # the contributor's sibling checkouts are never inspected.
        assert SYSTEM_GIT is not None
        root = self.parent / "opentlv-workspace"
        root.mkdir()
        for name in ("repositories.toml", "opentlv.code-workspace"):
            shutil.copyfile(REPOSITORY_ROOT / name, root / name)
        script = copy_scripts(root) / "bootstrap.py"
        before = tree(self.parent)

        result = run(str(script), "--dry-run", "--git", str(SYSTEM_GIT), cwd=root)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Transport: https\n", result.stdout)
        names = (
            ".github",
            "opentlv",
            "opentlv-corpus",
            "opentlv-probe",
            "opentlv-testlab",
        )
        lines = result.stdout.splitlines()
        self.assertEqual(
            [line for line in lines if line.startswith("    checkout:")],
            [f"    checkout: {self.parent / name}" for name in names],
        )
        self.assertEqual(
            [line for line in lines if line.startswith("    remote:")],
            [f"    remote:   https://github.com/OpenTLV/{name}.git" for name in names],
        )
        self.assertUnchanged(before)

    @unittest.skipIf(SYSTEM_GIT is None, "Git is not installed")
    def test_dry_run_reports_existing_checkouts_and_conflicts(self) -> None:
        assert SYSTEM_GIT is not None
        root = make_host(self.parent / "work")
        work = root.parent
        dirty = make_checkout(
            work / ".github", origin="git@github.com:OpenTLV/.github.git"
        )
        write_text(dirty / "README.md", "uncommitted change\n")
        make_checkout(work / "opentlv", origin="https://github.com/OpenTLV/other.git")
        before = snapshot(self.parent)

        result = run(
            str(SCRIPT),
            "--dry-run",
            "--root",
            str(root),
            "--git",
            str(SYSTEM_GIT),
            cwd=self.parent,
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        stdout = result.stdout.splitlines()
        self.assertEqual(
            [line for line in stdout if line.startswith("    status:")],
            [
                "    status:   existing checkout, left unchanged",
                "    status:   conflict",
            ],
        )
        self.assertEqual(
            stdout[-1],
            "Resolved 2 managed repositories: 1 existing, 0 missing, "
            "1 conflicting; no files were changed.",
        )
        self.assertEqual(
            result.stderr.splitlines(),
            [
                f"error: github.com/OpenTLV/opentlv: {work / 'opentlv'}: has the "
                "remote 'origin' https://github.com/OpenTLV/other.git, which "
                "identifies github.com/OpenTLV/other, not github.com/OpenTLV/opentlv; "
                "move it aside so that bootstrap can clone the repository here",
                "1 conflicting checkout(s) found; no files were changed.",
            ],
        )
        self.assertEqual(snapshot(self.parent), before)

    @unittest.skipIf(SYSTEM_GIT is None, "Git is not installed")
    def test_relative_root_is_resolved_against_the_current_directory(self) -> None:
        assert SYSTEM_GIT is not None
        root = make_host(self.parent, name="ws")
        result = run(
            str(SCRIPT),
            "--dry-run",
            "--root",
            "ws",
            "--git",
            str(SYSTEM_GIT),
            cwd=self.parent,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(lines[0], f"Host checkout: {root}")
        self.assertEqual(lines[1], f"Parent directory: {self.parent}")
        self.assertIn(f"    checkout: {self.parent / 'opentlv'}", lines)

    @unittest.skipIf(SYSTEM_GIT is None, "Git is not installed")
    def test_dry_run_with_every_checkout_valid_succeeds(self) -> None:
        assert SYSTEM_GIT is not None
        root = make_host(self.parent)
        for item in VALID_ENTRIES:
            make_checkout(
                self.parent / item["directory"],
                origin=f"git@github.com:OpenTLV/{item['name']}.git",
            )
        before = snapshot(self.parent)

        result = run(
            str(SCRIPT),
            "--dry-run",
            "--root",
            str(root),
            "--git",
            str(SYSTEM_GIT),
            cwd=self.parent,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        stdout = result.stdout.splitlines()
        self.assertEqual(
            [line for line in stdout if line.startswith("    status:")],
            ["    status:   existing checkout, left unchanged"] * 2,
        )
        self.assertEqual(
            stdout[-1],
            "Resolved 2 managed repositories: 2 existing, 0 missing, "
            "0 conflicting; no files were changed.",
        )
        self.assertEqual(snapshot(self.parent), before)

    def test_missing_git_fails_without_changes(self) -> None:
        root = make_host(self.parent)
        empty = self.parent / "empty"
        empty.mkdir()
        before = tree(self.parent)
        result = run(str(SCRIPT), "--root", str(root), cwd=self.parent, path=str(empty))
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        lines = result.stderr.splitlines()
        self.assertEqual(len(lines), 2, lines)
        self.assertTrue(lines[0].startswith("error: git: "), lines[0])
        self.assertIn("not found in the absolute PATH directories", lines[0])
        self.assertIn("pass its location with --git", lines[0])
        self.assertEqual(lines[1], "1 problem(s) found; no files were changed.")
        self.assertUnchanged(before)

    def test_explicit_git_that_is_not_git(self) -> None:
        root = make_host(self.parent)
        before = tree(self.parent)
        result = run(
            str(SCRIPT), "--root", str(root), "--git", sys.executable, cwd=self.parent
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("does not look like Git", result.stderr)
        self.assertUnchanged(before)

    def test_invalid_inventory_and_missing_git_are_reported_together(self) -> None:
        root = make_host(self.parent, inventory="version = 1\n")
        before = tree(self.parent)
        result = run(
            str(SCRIPT),
            "--root",
            str(root),
            "--git",
            str(self.parent / "missing"),
            cwd=self.parent,
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(
            result.stderr.splitlines()[0],
            "error: repositories.toml: missing required key 'repositories'",
        )
        self.assertIn("error: git: --git ", result.stderr)
        self.assertIn("2 problem(s) found; no files were changed.", result.stderr)
        self.assertUnchanged(before)

    def test_invalid_arguments_fail_without_changes(self) -> None:
        root = make_host(self.parent)
        cases = {
            ("--transport", "ftp"): "invalid choice: 'ftp'",
            ("--transport",): "expected one argument",
            ("--root", str(self.parent / "missing")): "is not a directory",
            ("--unknown",): "unrecognized arguments: --unknown",
            ("extra",): "unrecognized arguments: extra",
        }
        before = tree(self.parent)
        for args, fragment in cases.items():
            with self.subTest(args=args):
                result = run(str(SCRIPT), "--root", str(root), *args, cwd=self.parent)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                self.assertIn(fragment, result.stderr)
        self.assertUnchanged(before)


@unittest.skipIf(SYSTEM_GIT is None, "Git is not installed")
class BootstrapRunTest(unittest.TestCase):
    """Run bootstrap with SSH remotes served from local bare repositories."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        fixtures = base / "fixtures"
        fixtures.mkdir()
        self.remotes = fixtures / "remotes"
        # Fixture commands see the same configuration as the script.
        isolate_git(self, fixtures, remotes=self.remotes)
        self.work = base / "work"

    def bootstrap(self, root: Path) -> subprocess.CompletedProcess[str]:
        assert SYSTEM_GIT is not None
        return run(
            str(SCRIPT),
            "--root",
            str(root),
            "--git",
            str(SYSTEM_GIT),
            "--transport",
            "ssh",
            cwd=self.work,
        )

    def statuses(self, result: subprocess.CompletedProcess[str]) -> list[str]:
        return [
            line.removeprefix("    status:   ")
            for line in result.stdout.splitlines()
            if line.startswith("    status:")
        ]

    def test_fresh_setup_clones_every_sibling_and_repeat_skips_them(self) -> None:
        root = make_host(self.work)
        for item in VALID_ENTRIES:
            make_remote(self.remotes, item["owner"], item["name"])

        first = self.bootstrap(root)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(first.stderr, "")
        self.assertEqual(self.statuses(first), ["cloned", "cloned"])
        self.assertEqual(
            first.stdout.splitlines()[-1],
            "Bootstrapped 2 managed repositories: 2 cloned, 0 skipped, "
            "0 conflicting, 0 failed, 0 not cloned.",
        )
        for item in VALID_ENTRIES:
            checkout = self.work / item["directory"]
            self.assertEqual(
                run_git("remote", "get-url", "origin", cwd=checkout).strip(),
                f"git@github.com:OpenTLV/{item['name']}.git",
            )
            self.assertEqual(
                (checkout / "README.md").read_text(encoding="utf-8"), "fixture\n"
            )
        # Only the managed checkouts were created; nothing was built or installed.
        self.assertEqual(
            sorted(path.name for path in self.work.iterdir()),
            [".github", "opentlv", "opentlv-workspace"],
        )

        before = snapshot(self.work)
        second = self.bootstrap(root)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(second.stderr, "")
        self.assertEqual(
            self.statuses(second),
            ["existing checkout, skipped", "existing checkout, skipped"],
        )
        self.assertEqual(
            second.stdout.splitlines()[-1],
            "Bootstrapped 2 managed repositories: 0 cloned, 2 skipped, "
            "0 conflicting, 0 failed, 0 not cloned.",
        )
        self.assertEqual(snapshot(self.work), before)

    def test_mixed_outcomes_report_failure_and_continue(self) -> None:
        entries = (
            VALID_ENTRIES[0],
            {
                "host": "github.com",
                "owner": "OpenTLV",
                "name": "example",
                "directory": "example",
            },
            VALID_ENTRIES[1],
        )
        root = make_host(self.work, inventory=inventory_text(entries))
        existing = make_checkout(
            self.work / ".github", origin="https://github.com/OpenTLV/.github"
        )
        write_text(existing / "README.md", "uncommitted change\n")
        make_remote(self.remotes, "OpenTLV", "example")
        # No remote is served for opentlv, so its clone fails.
        before = snapshot(existing)

        result = self.bootstrap(root)

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(
            self.statuses(result),
            ["existing checkout, skipped", "cloned", "clone failed"],
        )
        self.assertEqual(
            result.stdout.splitlines()[-1],
            "Bootstrapped 3 managed repositories: 1 cloned, 1 skipped, "
            "0 conflicting, 1 failed, 0 not cloned.",
        )
        stderr = result.stderr.splitlines()
        self.assertEqual(len(stderr), 2, stderr)
        self.assertTrue(
            stderr[0].startswith(
                f"error: github.com/OpenTLV/opentlv: {self.work / 'opentlv'}: "
                "cannot be cloned: git clone failed with exit status "
            ),
            stderr[0],
        )
        self.assertTrue(
            stderr[0].endswith("; nothing was created at the path"), stderr[0]
        )
        self.assertNotIn(str(self.remotes), result.stderr)
        self.assertEqual(
            stderr[1],
            "1 clone(s) failed. Resolve the problems and run bootstrap again; "
            "it skips the checkouts that are already valid.",
        )
        self.assertEqual(snapshot(existing), before)
        self.assertTrue((self.work / "example" / ".git").is_dir())
        self.assertFalse((self.work / "opentlv").exists())

        # Once the remote is available, a repeated run completes the setup.
        make_remote(self.remotes, "OpenTLV", "opentlv")
        again = self.bootstrap(root)
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(
            self.statuses(again),
            ["existing checkout, skipped", "existing checkout, skipped", "cloned"],
        )

    def test_unmanaged_siblings_are_left_alone(self) -> None:
        root = make_host(self.work)
        for item in VALID_ENTRIES:
            make_remote(self.remotes, item["owner"], item["name"])
        notes = self.work / "notes"
        notes.mkdir()
        write_text(notes / "todo.txt", "keep me\n")
        unrelated = make_checkout(
            self.work / "unrelated", origin="https://github.com/OpenTLV/other.git"
        )
        write_text(self.work / "scratch.txt", "keep me\n")
        before = {path: snapshot(path) for path in (notes, unrelated)}

        result = self.bootstrap(root)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.statuses(result), ["cloned", "cloned"])
        for path, content in before.items():
            self.assertEqual(snapshot(path), content)
            self.assertNotIn(str(path), result.stdout + result.stderr)
        self.assertEqual(
            (self.work / "scratch.txt").read_text(encoding="utf-8"), "keep me\n"
        )

    def test_clone_that_fails_verification_is_kept_and_reported(self) -> None:
        root = make_host(self.work)
        for item in VALID_ENTRIES:
            make_remote(self.remotes, item["owner"], item["name"])
        # The SSH remotes are rewritten to local paths, which are not
        # identities, so each clone succeeds but fails verification.
        run_git(
            "config",
            "--global",
            f"url.{self.remotes.as_posix()}/.insteadOf",
            "git@github.com:",
            cwd=self.work,
        )

        result = self.bootstrap(root)

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.statuses(result), ["clone failed", "clone failed"])
        self.assertEqual(
            result.stdout.splitlines()[-1],
            "Bootstrapped 2 managed repositories: 0 cloned, 0 skipped, "
            "0 conflicting, 2 failed, 0 not cloned.",
        )
        stderr = result.stderr.splitlines()
        self.assertEqual(len(stderr), 3, stderr)
        for line, item in zip(stderr[:2], VALID_ENTRIES, strict=True):
            self.assertTrue(
                line.startswith(
                    f"error: github.com/OpenTLV/{item['name']}: "
                    f"{self.work / item['directory']}: was cloned but failed "
                    "verification: has the remote 'origin' <redacted remote>"
                ),
                line,
            )
            self.assertTrue(line.endswith("the clone was left in place"), line)
        self.assertTrue(stderr[2].startswith("2 clone(s) failed."), stderr[2])
        for remotes in (str(self.remotes), self.remotes.as_posix()):
            self.assertNotIn(remotes, result.stderr)
        for item in VALID_ENTRIES:
            checkout = self.work / item["directory"]
            self.assertEqual(
                (checkout / "README.md").read_text(encoding="utf-8"), "fixture\n"
            )

        # The clones stay in place, so the next run reports them as
        # conflicts and changes nothing.
        before = snapshot(self.work)
        again = self.bootstrap(root)
        self.assertEqual(again.returncode, 1, again.stderr)
        self.assertEqual(
            self.statuses(again),
            ["conflict, left unchanged", "conflict, left unchanged"],
        )
        self.assertEqual(snapshot(self.work), before)

    def test_conflict_blocks_every_clone_and_redacts_credentials(self) -> None:
        root = make_host(self.work)
        for item in VALID_ENTRIES:
            make_remote(self.remotes, item["owner"], item["name"])
        make_checkout(
            self.work / "opentlv",
            origin="https://user:token@github.com/OpenTLV/other.git",
        )
        before = snapshot(self.work)

        result = self.bootstrap(root)

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(
            self.statuses(result), ["missing, not cloned", "conflict, left unchanged"]
        )
        self.assertEqual(
            result.stdout.splitlines()[-1],
            "Bootstrapped 2 managed repositories: 0 cloned, 0 skipped, "
            "1 conflicting, 0 failed, 1 not cloned.",
        )
        self.assertEqual(
            result.stderr.splitlines(),
            [
                f"error: github.com/OpenTLV/opentlv: {self.work / 'opentlv'}: has the "
                "remote 'origin' https://***@github.com/OpenTLV/other.git, which "
                "identifies github.com/OpenTLV/other, not github.com/OpenTLV/opentlv; "
                "move it aside so that bootstrap can clone the repository here",
                "1 conflicting checkout(s) found; no repositories were cloned. "
                "Resolve the conflicts and run bootstrap again.",
            ],
        )
        self.assertNotIn("token", result.stdout + result.stderr)
        self.assertEqual(snapshot(self.work), before)


if __name__ == "__main__":
    unittest.main()
