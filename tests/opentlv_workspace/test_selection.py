# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

from __future__ import annotations

import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from opentlv_workspace import checkouts, selection, verification
from opentlv_workspace.bootstrap import GIT_SOURCE, Target
from opentlv_workspace.checkouts import CheckoutState, CheckoutStatus
from opentlv_workspace.git import Git, GitError, query_git, run_bounded
from opentlv_workspace.inventory import Repository
from opentlv_workspace.manifest import Pin
from opentlv_workspace.remotes import Transport, remote_url
from opentlv_workspace.selection import (
    CHECKOUT_TIMEOUT_SECONDS,
    FETCH_TIMEOUT_SECONDS,
    SETUP_TIMEOUT_SECONDS,
    TEMPORARY_PREFIX,
    TEMPORARY_SOURCE,
    Component,
    IntegrationError,
    IntegrationPlan,
    Scenario,
    Selection,
    checkout_pinned,
    pair_pins,
    plan_integration,
    remote_checkouts,
    remove_tree,
    select_siblings,
)
from opentlv_workspace.verification import Check, Verification
from tests.support import (
    SYSTEM_GIT,
    inventory_text,
    isolate_git,
    make_checkout,
    make_host,
    make_remote,
    manifest_text,
    pin,
    run_git,
    snapshot,
    write_text,
)

GITHUB = Repository("github.com", "OpenTLV", ".github", ".github")
OPENTLV = Repository("github.com", "OpenTLV", "opentlv", "opentlv")
INVENTORY = (GITHUB, OPENTLV)
READ_ONLY_COMMANDS = {
    ("rev-parse",),
    ("remote",),
    ("remote", "get-url", "origin"),
}
UNKNOWN_COMMIT = "3" * 40


def subcommand(args: tuple[str, ...]) -> tuple[str, tuple[str, ...]]:
    """Split Git arguments into the subcommand and its arguments.

    The configuration options given with ``-c`` before the subcommand are
    skipped; :func:`options` returns them.
    """
    index = 0
    while args[index] == "-c":
        index += 2
    return args[index], args[index + 1 :]


def options(args: tuple[str, ...]) -> dict[str, str]:
    """Return the ``-c`` options that precede the subcommand in ``args``."""
    result = {}
    index = 0
    while args[index] == "-c":
        key, _, value = args[index + 1].partition("=")
        result[key] = value
        index += 2
    return result


def commit(path: Path, text: str) -> str:
    """Change README.md in the checkout ``path``, commit it, and return the SHA."""
    write_text(path / "README.md", text)
    run_git(
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "--quiet",
        "--all",
        f"--message={text.strip()}",
        cwd=path,
    )
    return head(path)


def head(path: Path) -> str:
    return run_git("rev-parse", "HEAD", cwd=path).strip()


class PairPinsTest(unittest.TestCase):
    def pins(self, *revisions: str) -> tuple[Pin, ...]:
        return tuple(
            Pin(repository.host, repository.owner, repository.name, revision)
            for repository, revision in zip(INVENTORY, revisions, strict=True)
        )

    def test_pairs_in_inventory_order_with_remote_urls(self) -> None:
        for transport in Transport:
            with self.subTest(transport):
                components = pair_pins(
                    INVENTORY, self.pins("1" * 40, "2" * 40), transport
                )
                self.assertEqual(
                    components,
                    (
                        Component(GITHUB, "1" * 40, remote_url(GITHUB, transport)),
                        Component(OPENTLV, "2" * 40, remote_url(OPENTLV, transport)),
                    ),
                )

    def test_rejects_pins_that_do_not_match_the_inventory(self) -> None:
        pins = self.pins("1" * 40, "2" * 40)
        cases = {
            "missing": pins[:1],
            "extra": (*pins, Pin("github.com", "OpenTLV", "extra", "4" * 40)),
            "reordered": (pins[1], pins[0]),
            "other spelling": (
                pins[0],
                Pin("github.com", "opentlv", "opentlv", "2" * 40),
            ),
        }
        for name, case in cases.items():
            with self.subTest(name):
                with self.assertRaises(ValueError):
                    pair_pins(INVENTORY, case, Transport.HTTPS)


@unittest.skipIf(SYSTEM_GIT is None, "Git is not installed")
class PlanIntegrationTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        assert SYSTEM_GIT is not None
        self.git = SYSTEM_GIT

    def test_pairs_every_managed_repository_with_its_pin(self) -> None:
        host = make_host(self.base)
        plan = plan_integration(host, Transport.SSH, git=self.git)
        self.assertEqual(plan.host, host)
        self.assertIs(plan.transport, Transport.SSH)
        self.assertEqual(plan.git.executable, self.git)
        self.assertEqual(
            plan.components,
            (
                Component(GITHUB, "1" * 40, "git@github.com:OpenTLV/.github.git"),
                Component(OPENTLV, "2" * 40, "git@github.com:OpenTLV/opentlv.git"),
            ),
        )

    def test_defaults_to_https(self) -> None:
        plan = plan_integration(make_host(self.base), git=self.git)
        self.assertIs(plan.transport, Transport.HTTPS)
        self.assertEqual(
            [component.url for component in plan.components],
            [
                "https://github.com/OpenTLV/.github.git",
                "https://github.com/OpenTLV/opentlv.git",
            ],
        )

    def test_creates_nothing(self) -> None:
        make_host(self.base)
        before = snapshot(self.base)
        plan_integration(self.base / "opentlv-workspace", git=self.git)
        self.assertEqual(snapshot(self.base), before)

    def test_reports_every_problem_together(self) -> None:
        pins = [pin(name=".github", revision="main")]
        host = make_host(self.base, manifest=manifest_text(pins))
        with self.assertRaises(IntegrationError) as context:
            plan_integration(host, git=None, search_path="")
        messages = [str(item) for item in context.exception.diagnostics]
        self.assertTrue(
            any("integration.toml: entry 1: revision: 'main'" in m for m in messages),
            messages,
        )
        self.assertTrue(
            any(item.source == GIT_SOURCE for item in context.exception.diagnostics),
            messages,
        )

    def test_invalid_inventory_skips_the_membership_check(self) -> None:
        host = make_host(self.base, inventory=inventory_text([]))
        with self.assertRaises(IntegrationError) as context:
            plan_integration(host, git=self.git)
        messages = [str(item) for item in context.exception.diagnostics]
        self.assertEqual(len(messages), 1, messages)
        self.assertTrue(messages[0].startswith("repositories.toml: "), messages)


class _ScenarioTest(unittest.TestCase):
    """Fixture: a host, local remotes, and pins of fixture commits."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        assert SYSTEM_GIT is not None
        self.git = Git(SYSTEM_GIT, "test")
        self.remotes = self.base / "remotes"
        isolate_git(self, self.base, remotes=self.remotes)
        self.parent = self.base / "parent"
        self.parent.mkdir()
        self.sources: dict[str, Path] = {}
        self.revisions: dict[str, str] = {}
        for repository in INVENTORY:
            bare = make_remote(self.remotes, repository.owner, repository.name)
            # Like GitHub, serve any commit reachable from a branch, also to
            # clients that use protocol version 0.
            run_git("config", "uploadpack.allowReachableSHA1InWant", "true", cwd=bare)
            source = self.remotes.parent / "sources" / repository.owner
            self.sources[repository.name] = source / repository.name
            self.revisions[repository.name] = head(source / repository.name)
        self.host = make_host(self.parent)

    def plan(self, **revisions: str) -> IntegrationPlan:
        merged = {**self.revisions, **revisions}
        components = tuple(
            Component(
                repository,
                merged[repository.name],
                remote_url(repository, Transport.SSH),
            )
            for repository in INVENTORY
        )
        return IntegrationPlan(self.host, Transport.SSH, self.git, components)

    def push(self, name: str, text: str) -> str:
        """Commit to the source of ``name``, push it to the remote, return the SHA."""
        source = self.sources[name]
        revision = commit(source, text)
        bare = self.remotes / "OpenTLV" / f"{name}.git"
        run_git("push", "--quiet", str(bare), "main", cwd=source)
        return revision

    def make_siblings(self) -> dict[str, Path]:
        paths = {}
        for repository in INVENTORY:
            path = self.parent / repository.directory
            run_git(
                "clone",
                "--quiet",
                remote_url(repository, Transport.SSH),
                str(path),
                cwd=self.parent,
            )
            paths[repository.name] = path
        return paths

    def assertProblem(self, selected: Selection, name: str, *fragments: str) -> str:
        checkout = next(
            item
            for item in selected.checkouts
            if item.component.repository.name == name
        )
        assert checkout.problem is not None, checkout
        for fragment in fragments:
            self.assertIn(fragment, checkout.problem)
        return checkout.problem


@unittest.skipIf(SYSTEM_GIT is None, "Git is not installed")
class SelectSiblingsTest(_ScenarioTest):
    def test_selects_the_existing_checkout_of_each_managed_repository(self) -> None:
        paths = self.make_siblings()
        selected = select_siblings(self.plan())
        self.assertIs(selected.scenario, Scenario.SIBLING)
        self.assertEqual(selected.directory, self.parent)
        self.assertTrue(selected.valid, selected.diagnostics)
        self.assertEqual(selected.diagnostics, ())
        self.assertEqual(
            [checkout.path for checkout in selected.checkouts],
            [paths[".github"], paths["opentlv"]],
        )
        self.assertEqual(
            [checkout.component for checkout in selected.checkouts],
            list(self.plan().components),
        )
        for checkout in selected.checkouts:
            verified = checkout.verification
            assert verified is not None
            self.assertTrue(verified.verified)
            self.assertEqual(verified.revision, checkout.component.revision)
            self.assertEqual(verified.origin, checkout.component.repository.identity)

    def test_selects_only_managed_repositories(self) -> None:
        self.make_siblings()
        make_checkout(self.parent / "other", origin="git@github.com:OpenTLV/other.git")
        selected = select_siblings(self.plan())
        self.assertEqual(
            [checkout.path.name for checkout in selected.checkouts],
            [".github", "opentlv"],
        )

    def test_leaves_developer_checkouts_unchanged(self) -> None:
        paths = self.make_siblings()
        # Work in progress that a fetch, reset, checkout, or clean would
        # change: another branch, a commit ahead of the pin, staged and
        # unstaged changes, and untracked and ignored files.
        work = paths["opentlv"]
        run_git("switch", "--quiet", "--create", "feature", cwd=work)
        commit(work, "local work\n")
        write_text(work / "staged.txt", "staged\n")
        run_git("add", "staged.txt", cwd=work)
        write_text(work / "README.md", "unstaged\n")
        write_text(work / "untracked.txt", "untracked\n")
        write_text(work / ".git" / "info" / "exclude", "*.log\n")
        write_text(work / "ignored.log", "ignored\n")
        # A checkout at the pin with only untracked files runs every check.
        write_text(paths[".github"] / "untracked.txt", "untracked\n")
        self.push("opentlv", "newer upstream commit\n")
        before = snapshot(self.base)
        commands: list[tuple[str, ...]] = []

        def record(
            git: Path, directory: Path, *args: str, options: tuple[str, ...] = ()
        ) -> object:
            commands.append(args[:3] if args[0] == "remote" else args[:1])
            return query_git(git, directory, *args, options=options)

        with (
            mock.patch.object(checkouts, "query_git", side_effect=record),
            mock.patch.object(verification, "query_git", side_effect=record),
            mock.patch.object(
                selection, "run_bounded", side_effect=AssertionError("ran Git")
            ),
        ):
            selected = select_siblings(self.plan())
        self.assertProblem(selected, ".github", "has uncommitted changes")
        self.assertProblem(selected, "opentlv", "not at the pinned commit")
        self.assertEqual(snapshot(self.base), before)
        self.assertEqual(
            set(commands),
            READ_ONLY_COMMANDS | {("ls-files",), ("status",)},
        )

    def test_checkout_at_another_revision_is_rejected_unchanged(self) -> None:
        paths = self.make_siblings()
        newer = self.push("opentlv", "newer\n")
        run_git("pull", "--quiet", "--ff-only", cwd=paths["opentlv"])
        before = snapshot(self.base)
        selected = select_siblings(self.plan())
        self.assertProblem(
            selected,
            "opentlv",
            f"is at {newer}, not at the pinned commit {self.revisions['opentlv']}",
        )
        self.assertIsNone(selected.checkouts[0].problem)
        verified = selected.checkouts[1].verification
        assert verified is not None
        self.assertIs(verified.failed, Check.REVISION)
        self.assertEqual(verified.revision, newer)
        self.assertEqual(head(paths["opentlv"]), newer)
        self.assertEqual(snapshot(self.base), before)

    def test_dirty_checkout_is_rejected_unchanged(self) -> None:
        paths = self.make_siblings()
        write_text(paths["opentlv"] / "README.md", "unstaged\n")
        write_text(paths["opentlv"] / "untracked.txt", "untracked\n")
        before = snapshot(self.base)
        selected = select_siblings(self.plan())
        self.assertProblem(
            selected,
            "opentlv",
            "has uncommitted changes: 1 changed tracked path and 1 untracked path",
        )
        self.assertIsNone(selected.checkouts[0].problem)
        self.assertEqual(snapshot(self.base), before)

    def test_missing_checkout_is_reported_and_never_cloned(self) -> None:
        paths = self.make_siblings()
        missing = paths[".github"]
        remove_tree(missing)
        before = snapshot(self.base)
        selected = select_siblings(self.plan())
        self.assertFalse(selected.valid)
        self.assertEqual(len(selected.checkouts), 2)
        problem = self.assertProblem(
            selected, ".github", "is missing", "never clones", "bootstrap.py"
        )
        verified = selected.checkouts[0].verification
        assert verified is not None
        self.assertIs(verified.failed, Check.CHECKOUT)
        self.assertEqual(
            [str(item) for item in selected.diagnostics],
            [f"github.com/OpenTLV/.github: {missing}: {problem}"],
        )
        self.assertIsNone(selected.checkouts[1].problem)
        self.assertEqual(snapshot(self.base), before)

    def test_conflicting_checkout_is_reported_unchanged(self) -> None:
        self.make_siblings()
        wrong = self.parent / "opentlv"
        run_git(
            "remote", "set-url", "origin", "git@github.com:Other/opentlv.git", cwd=wrong
        )
        before = snapshot(self.base)
        selected = select_siblings(self.plan())
        self.assertProblem(
            selected,
            "opentlv",
            "identifies github.com/Other/opentlv, not github.com/OpenTLV/opentlv",
        )
        self.assertIsNone(selected.checkouts[0].problem)
        self.assertEqual(snapshot(self.base), before)

    def test_directory_that_is_not_a_checkout_is_reported(self) -> None:
        self.make_siblings()
        remove_tree(self.parent / ".github")
        (self.parent / ".github").mkdir()
        selected = select_siblings(self.plan())
        self.assertProblem(selected, ".github", "is not a Git checkout")


@unittest.skipIf(SYSTEM_GIT is None, "Git is not installed")
class RemoteCheckoutsTest(_ScenarioTest):
    def setUp(self) -> None:
        super().setUp()
        self.temporary = self.base / "temporary"
        self.temporary.mkdir()

    def test_checks_out_exactly_the_pinned_commits(self) -> None:
        older = self.revisions["opentlv"]
        self.push("opentlv", "newer\n")
        run_git("tag", "v1", cwd=self.sources["opentlv"])
        run_git(
            "push",
            "--quiet",
            str(self.remotes / "OpenTLV" / "opentlv.git"),
            "v1",
            cwd=self.sources["opentlv"],
        )
        plan = self.plan(opentlv=older)
        with remote_checkouts(plan, base=self.temporary) as selected:
            root = selected.directory
            self.assertIs(selected.scenario, Scenario.REMOTE)
            self.assertTrue(selected.valid, selected.diagnostics)
            self.assertEqual(root.parent, self.temporary)
            self.assertTrue(root.name.startswith(TEMPORARY_PREFIX))
            self.assertEqual(sorted(os.listdir(root)), [".github", "opentlv"])
            for checkout, component in zip(
                selected.checkouts, plan.components, strict=True
            ):
                path = checkout.path
                self.assertEqual(checkout.component, component)
                self.assertEqual(path, root / component.repository.directory)
                self.assertEqual(head(path), component.revision)
                self.assertEqual(
                    run_git("rev-parse", "--abbrev-ref", "HEAD", cwd=path).strip(),
                    "HEAD",
                )
                self.assertEqual(
                    run_git("remote", "get-url", "origin", cwd=path).strip(),
                    component.url,
                )
                self.assertEqual(run_git("tag", cwd=path), "")
                self.assertEqual(run_git("status", "--porcelain", cwd=path), "")
                verified = checkout.verification
                assert verified is not None
                self.assertTrue(verified.verified)
                self.assertEqual(verified.revision, component.revision)
            self.assertEqual(
                (root / "opentlv" / "README.md").read_text(encoding="utf-8"),
                "fixture\n",
            )
        self.assertFalse(root.exists())
        self.assertEqual(os.listdir(self.temporary), [])

    def test_uses_the_system_temporary_directory_by_default(self) -> None:
        with mock.patch.object(tempfile, "tempdir", str(self.temporary)):
            with remote_checkouts(self.plan()) as selected:
                self.assertEqual(selected.directory.parent, self.temporary)
                self.assertTrue(selected.valid, selected.diagnostics)
        self.assertEqual(os.listdir(self.temporary), [])

    def test_leaves_developer_checkouts_and_remotes_unchanged(self) -> None:
        paths = self.make_siblings()
        write_text(paths["opentlv"] / "untracked.txt", "keep\n")
        self.push("opentlv", "newer\n")
        before = snapshot(self.base)
        with remote_checkouts(self.plan(), base=self.temporary) as selected:
            self.assertTrue(selected.valid, selected.diagnostics)
        self.assertEqual(snapshot(self.base), before)

    def test_removes_the_directory_when_the_block_fails(self) -> None:
        with self.assertRaises(RuntimeError):
            with remote_checkouts(self.plan(), base=self.temporary) as selected:
                root = selected.directory
                raise RuntimeError("integration failed")
        self.assertFalse(root.exists())
        self.assertEqual(os.listdir(self.temporary), [])

    def test_unknown_commit_is_reported_and_the_others_continue(self) -> None:
        with remote_checkouts(
            self.plan(opentlv=UNKNOWN_COMMIT), base=self.temporary
        ) as selected:
            self.assertFalse(selected.valid)
            problem = self.assertProblem(
                selected,
                "opentlv",
                f"cannot be checked out at {UNKNOWN_COMMIT}",
                "git fetch failed with exit status",
                "the pinned commit exists",
            )
            self.assertNotIn("fatal", problem)
            # Verification never ran, so nothing was observed.
            self.assertIsNone(selected.checkouts[1].verification)
            self.assertIsNone(selected.checkouts[0].problem)
            self.assertEqual(
                head(selected.checkouts[0].path), self.revisions[".github"]
            )
            self.assertEqual(len(selected.diagnostics), 1)
        self.assertEqual(os.listdir(self.temporary), [])

    def test_unreachable_remote_is_reported(self) -> None:
        remove_tree(self.remotes / "OpenTLV" / ".github.git")
        with remote_checkouts(self.plan(), base=self.temporary) as selected:
            self.assertProblem(selected, ".github", "git fetch failed")
            self.assertIsNone(selected.checkouts[1].problem)
        self.assertEqual(os.listdir(self.temporary), [])

    def test_every_command_is_bounded_and_none_contacts_other_remotes(
        self,
    ) -> None:
        calls: list[tuple[tuple[str, ...], float]] = []

        def record(
            git: Path, directory: Path, *args: str, timeout: float
        ) -> subprocess.CompletedProcess[str]:
            calls.append((args, timeout))
            return run_bounded(git, directory, *args, timeout=timeout)

        with mock.patch.object(selection, "run_bounded", side_effect=record):
            with remote_checkouts(self.plan(), base=self.temporary) as selected:
                self.assertTrue(selected.valid, selected.diagnostics)
        names = [subcommand(args)[0] for args, _ in calls]
        self.assertEqual(
            sorted(set(names)), ["checkout", "config", "fetch", "init", "remote"]
        )
        for args, timeout in calls:
            name, rest = subcommand(args)
            expected = {
                "fetch": FETCH_TIMEOUT_SECONDS,
                "checkout": CHECKOUT_TIMEOUT_SECONDS,
            }.get(name, SETUP_TIMEOUT_SECONDS)
            self.assertEqual(timeout, expected, args)
            # Every command, including git init, runs without hooks,
            # background maintenance, or a file system monitor.
            settings = options(args)
            self.assertTrue(
                settings["core.hooksPath"].endswith(os.path.join(".git", "hooks")),
                settings,
            )
            self.assertEqual(settings["core.fsmonitor"], "false")
            self.assertEqual(settings["maintenance.auto"], "false")
            self.assertEqual(settings["gc.auto"], "0")
            self.assertEqual(settings["submodule.recurse"], "false")
            if name == "remote":
                self.assertEqual(rest[:2], ("add", "origin"))
        fetches = [subcommand(args)[1] for args, _ in calls if "fetch" in args]
        self.assertEqual(len(fetches), 2)
        for rest in fetches:
            self.assertIn("--depth=1", rest)
            self.assertIn("--no-tags", rest)
            self.assertIn("--no-recurse-submodules", rest)
            self.assertEqual(rest[-2], "origin")
        revisions = [subcommand(args)[1][-1] for args, _ in calls if "checkout" in args]
        self.assertEqual(
            revisions, [self.revisions[".github"], self.revisions["opentlv"]]
        )

    def test_timeout_is_reported(self) -> None:
        def slow(
            git: Path, directory: Path, *args: str, timeout: float
        ) -> subprocess.CompletedProcess[str]:
            if subcommand(args)[0] == "fetch":
                raise GitError(f"git fetch did not finish within {timeout} seconds")
            return run_bounded(git, directory, *args, timeout=timeout)

        with mock.patch.object(selection, "run_bounded", side_effect=slow):
            with remote_checkouts(self.plan(), base=self.temporary) as selected:
                for name in (".github", "opentlv"):
                    self.assertProblem(
                        selected,
                        name,
                        "cannot be checked out: git fetch did not finish within "
                        f"{FETCH_TIMEOUT_SECONDS} seconds",
                    )
        self.assertEqual(os.listdir(self.temporary), [])

    def test_failed_verification_is_reported(self) -> None:
        def conflict(target: Target, revision: str, git: Path) -> Verification:
            status = CheckoutStatus(target, CheckoutState.CONFLICT, "is odd")
            return Verification(status, Check.CLEAN_WORK_TREE, None, revision)

        with mock.patch.object(selection, "verify", side_effect=conflict):
            with remote_checkouts(self.plan(), base=self.temporary) as selected:
                self.assertProblem(
                    selected, "opentlv", "but failed verification: is odd"
                )
                verified = selected.checkouts[1].verification
                assert verified is not None
                self.assertIs(verified.failed, Check.CLEAN_WORK_TREE)
        self.assertEqual(os.listdir(self.temporary), [])

    def test_hooks_and_templates_of_the_user_configuration_do_not_run(
        self,
    ) -> None:
        marker = self.base / "hook-ran"
        hooks = self.base / "hooks"
        hooks.mkdir()
        script = f'#!/bin/sh\necho ran > "{marker.as_posix()}"\n'
        for name in ("post-checkout", "reference-transaction"):
            write_text(hooks / name, script)
            (hooks / name).chmod(0o755)
        templates = self.base / "templates"
        (templates / "hooks").mkdir(parents=True)
        write_text(templates / "hooks" / "post-checkout", script)
        (templates / "hooks" / "post-checkout").chmod(0o755)
        write_text(templates / "template-marker", "copied\n")
        run_git("config", "--global", "core.hooksPath", hooks.as_posix(), cwd=self.base)
        run_git(
            "config",
            "--global",
            "init.templateDir",
            templates.as_posix(),
            cwd=self.base,
        )
        # The hook runs in an ordinary checkout, so the fixture would detect it.
        control = make_checkout(self.base / "control")
        run_git("checkout", "--quiet", "--detach", "HEAD", cwd=control)
        self.assertTrue(marker.exists())
        marker.unlink()

        with remote_checkouts(self.plan(), base=self.temporary) as selected:
            self.assertTrue(selected.valid, selected.diagnostics)
            for checkout in selected.checkouts:
                git_dir = checkout.path / ".git"
                self.assertFalse((git_dir / "template-marker").exists())
                self.assertFalse((git_dir / "hooks").exists())
        self.assertFalse(marker.exists())

    def test_cannot_create_the_directory(self) -> None:
        missing = self.base / "missing"
        with self.assertRaises(IntegrationError) as context:
            with remote_checkouts(self.plan(), base=missing):
                self.fail("the block must not run")
        (diagnostic,) = context.exception.diagnostics
        self.assertEqual(diagnostic.source, TEMPORARY_SOURCE)
        self.assertEqual(diagnostic.location, str(missing))
        self.assertIn("cannot be created", diagnostic.message)
        self.assertFalse(missing.exists())

    def test_cleanup_failure_names_the_directory(self) -> None:
        error = PermissionError(13, "Permission denied")
        with self.assertRaises(IntegrationError) as context:
            with mock.patch("shutil.rmtree", side_effect=error):
                with remote_checkouts(self.plan(), base=self.temporary) as selected:
                    root = selected.directory
        (diagnostic,) = context.exception.diagnostics
        self.assertEqual(diagnostic.source, TEMPORARY_SOURCE)
        self.assertEqual(diagnostic.location, str(root))
        self.assertIn("cannot be removed: Permission denied", diagnostic.message)
        self.assertIn("remove it by hand", diagnostic.message)
        remove_tree(root)

    def test_cleanup_failure_does_not_hide_the_failure_of_the_block(self) -> None:
        error = PermissionError(13, "Permission denied")
        with self.assertRaises(RuntimeError) as context:
            with mock.patch("shutil.rmtree", side_effect=error):
                with remote_checkouts(self.plan(), base=self.temporary) as selected:
                    root = selected.directory
                    raise RuntimeError("integration failed")
        self.assertEqual(str(context.exception), "integration failed")
        (note,) = context.exception.__notes__
        self.assertIn(f"{TEMPORARY_SOURCE}: {root}: cannot be removed", note)
        remove_tree(root)

    def test_existing_path_is_never_used(self) -> None:
        component = self.plan().components[1]
        existing = make_checkout(
            self.parent / "opentlv", origin=remote_url(OPENTLV, Transport.SSH)
        )
        write_text(existing / "untracked.txt", "keep\n")
        file = self.parent / "file"
        write_text(file, "keep\n")
        empty = self.parent / "empty"
        empty.mkdir()
        before = snapshot(self.parent)
        for path in (existing, file, empty):
            with self.subTest(path.name):
                with mock.patch.object(
                    selection, "run_bounded", side_effect=AssertionError("ran Git")
                ):
                    checkout = checkout_pinned(component, path, self.git)
                self.assertEqual(checkout.path, path)
                assert checkout.problem is not None
                self.assertIn("already exists and was not changed", checkout.problem)
        self.assertEqual(snapshot(self.parent), before)

    def test_path_that_cannot_be_inspected_is_never_used(self) -> None:
        component = self.plan().components[1]
        path = self.temporary / "opentlv"
        error = PermissionError(13, "Permission denied")
        with (
            mock.patch("os.lstat", side_effect=error),
            mock.patch.object(
                selection, "run_bounded", side_effect=AssertionError("ran Git")
            ),
        ):
            checkout = checkout_pinned(component, path, self.git)
        assert checkout.problem is not None
        self.assertIn("already exists", checkout.problem)
        self.assertFalse(path.exists())


class RemoveTreeTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()

    def test_removes_read_only_files(self) -> None:
        root = self.base / "root"
        (root / "objects").mkdir(parents=True)
        packed = root / "objects" / "pack.idx"
        write_text(packed, "data\n")
        packed.chmod(stat.S_IREAD)
        remove_tree(root)
        self.assertFalse(root.exists())

    def test_missing_directory_is_ignored(self) -> None:
        remove_tree(self.base / "missing")

    def test_does_not_follow_links(self) -> None:
        outside = self.base / "outside"
        outside.mkdir()
        write_text(outside / "keep.txt", "keep\n")
        root = self.base / "root"
        root.mkdir()
        try:
            os.symlink(outside, root / "link", target_is_directory=True)
        except OSError:
            # Without the symbolic link privilege on Windows, use a junction.
            if os.name != "nt":
                raise
            subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(root / "link"), str(outside)],
                check=True,
                capture_output=True,
            )
        remove_tree(root)
        self.assertFalse(root.exists())
        self.assertEqual(os.listdir(outside), ["keep.txt"])


if __name__ == "__main__":
    unittest.main()
