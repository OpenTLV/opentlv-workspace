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
from opentlv_workspace.checkouts import (
    GIT_SOURCE,
    HOST_SOURCE,
    CheckoutState,
    CheckoutStatus,
    Target,
)
from opentlv_workspace.git import Git, GitError, query_git, run_bounded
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
    components,
    plan_integration,
    remote_checkouts,
    remove_tree,
    select_existing,
)
from opentlv_workspace.submodules import Repository, Submodule
from opentlv_workspace.verification import Check, Verification
from tests.support import (
    SYSTEM_GIT,
    VALID_ENTRIES,
    commit_all,
    gitmodules_text,
    isolate_git,
    make_checkout,
    make_host,
    make_pinned_workspace,
    run_git,
    set_gitlinks,
    snapshot,
    write_text,
)

GITHUB = Repository("github.com", "OpenTLV", ".github", ".github")
OPENTLV = Repository("github.com", "OpenTLV", "opentlv", "opentlv")
MANAGED = (GITHUB, OPENTLV)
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
    return commit_all(path, text.strip())


def head(path: Path) -> str:
    return run_git("rev-parse", "HEAD", cwd=path).strip()


class ComponentsTest(unittest.TestCase):
    def test_keeps_submodule_order_with_remote_urls(self) -> None:
        submodules = (Submodule(GITHUB, "1" * 40), Submodule(OPENTLV, "2" * 40))
        for transport in Transport:
            with self.subTest(transport):
                self.assertEqual(
                    components(submodules, transport),
                    (
                        Component(GITHUB, "1" * 40, remote_url(GITHUB, transport)),
                        Component(OPENTLV, "2" * 40, remote_url(OPENTLV, transport)),
                    ),
                )


@unittest.skipIf(SYSTEM_GIT is None, "Git is not installed")
class PlanIntegrationTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        isolate_git(self, self.base)
        assert SYSTEM_GIT is not None
        self.git = SYSTEM_GIT

    def host(self, **options: object) -> Path:
        host = make_host(self.base / "parent", **options)  # type: ignore[arg-type]
        commit_all(host, "Add submodules")
        return host

    def test_pairs_every_managed_repository_with_its_pin(self) -> None:
        host = self.host()
        plan = plan_integration(host, Transport.SSH, git=self.git)
        self.assertEqual(plan.host, host)
        self.assertEqual(plan.git.executable, self.git)
        self.assertEqual(
            plan.components,
            (
                Component(GITHUB, "1" * 40, "git@github.com:OpenTLV/.github.git"),
                Component(OPENTLV, "2" * 40, "git@github.com:OpenTLV/opentlv.git"),
            ),
        )

    def test_defaults_to_https(self) -> None:
        plan = plan_integration(self.host(), git=self.git)
        self.assertEqual(
            [component.url for component in plan.components],
            [
                "https://github.com/OpenTLV/.github.git",
                "https://github.com/OpenTLV/opentlv.git",
            ],
        )

    def test_reads_the_head_commit_not_the_index(self) -> None:
        host = self.host()
        set_gitlinks(host, {"repos/opentlv": "3" * 40, "repos/extra": "4" * 40})
        write_text(host / ".gitmodules", "broken = [\n")
        plan = plan_integration(host, git=self.git)
        self.assertEqual(
            [component.revision for component in plan.components],
            ["1" * 40, "2" * 40],
        )

    def test_creates_nothing(self) -> None:
        host = self.host()
        before = snapshot(self.base)
        plan_integration(host, git=self.git)
        self.assertEqual(snapshot(self.base), before)

    def test_missing_git_is_reported(self) -> None:
        host = self.host()
        with self.assertRaises(IntegrationError) as context:
            plan_integration(host, git=None, search_path="")
        (diagnostic,) = context.exception.diagnostics
        self.assertEqual(diagnostic.source, GIT_SOURCE)

    def test_host_without_commit_is_reported(self) -> None:
        host = make_host(self.base / "parent")
        with self.assertRaises(IntegrationError) as context:
            plan_integration(host, git=self.git)
        (diagnostic,) = context.exception.diagnostics
        self.assertEqual(diagnostic.source, HOST_SOURCE)
        self.assertIn("has no commit checked out", diagnostic.message)

    def test_every_submodule_problem_is_reported(self) -> None:
        text = gitmodules_text(VALID_ENTRIES).replace("ignore = all", "ignore = none")
        host = self.host(gitmodules=text)
        with self.assertRaises(IntegrationError) as context:
            plan_integration(host, git=self.git)
        messages = [str(item) for item in context.exception.diagnostics]
        self.assertEqual(len(messages), 2, messages)
        for message in messages:
            self.assertIn("every submodule sets ignore = all", message)


class _ScenarioTest(unittest.TestCase):
    """Fixture: a host, local remotes, and pins of fixture commits."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        assert SYSTEM_GIT is not None
        self.git = Git(SYSTEM_GIT, "test")
        isolate_git(self, self.base, remotes=self.base / "remotes")
        self.workspace = make_pinned_workspace(self.base)
        self.host = self.workspace.host
        self.parent = self.workspace.parent
        self.repos = self.workspace.repos
        self.remotes = self.workspace.remotes
        self.sources = self.workspace.sources
        self.revisions = self.workspace.revisions

    def plan(self, **revisions: str) -> IntegrationPlan:
        merged = {**self.revisions, **revisions}
        components = tuple(
            Component(
                repository,
                merged[repository.name],
                remote_url(repository, Transport.SSH),
            )
            for repository in MANAGED
        )
        return IntegrationPlan(self.host, self.git, components)

    def push(self, name: str, text: str) -> str:
        """Commit to the source of ``name``, push it to the remote, return the SHA."""
        source = self.sources[name]
        revision = commit(source, text)
        bare = self.remotes / "OpenTLV" / f"{name}.git"
        run_git("push", "--quiet", str(bare), "main", cwd=source)
        return revision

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
class SelectExistingTest(_ScenarioTest):
    def test_selects_the_existing_checkout_of_each_managed_repository(self) -> None:
        paths = self.workspace.init_submodules()
        selected = select_existing(self.plan())
        self.assertIs(selected.scenario, Scenario.EXISTING)
        self.assertEqual(selected.directory, self.repos)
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

    def test_submodules_cloned_over_ssh_by_local_urls_are_accepted(self) -> None:
        # docs/development.md: override the clone URLs in the host's own
        # .git/config, which changes no global configuration.
        run_git("submodule", "--quiet", "init", cwd=self.host)
        for repository in MANAGED:
            run_git(
                "config",
                f"submodule.repos/{repository.directory}.url",
                f"git@github.com:{repository.owner}/{repository.name}.git",
                cwd=self.host,
            )
        run_git("submodule", "--quiet", "update", cwd=self.host)
        selected = select_existing(self.plan())
        self.assertEqual(selected.diagnostics, ())
        for checkout in selected.checkouts:
            verified = checkout.verification
            assert verified is not None
            self.assertTrue(verified.verified, checkout.problem)
            origin = run_git("remote", "get-url", "origin", cwd=checkout.path)
            self.assertTrue(origin.startswith("git@github.com:"), origin)
        self.assertEqual(run_git("status", "--porcelain", cwd=self.host), "")

    def test_selects_only_managed_repositories(self) -> None:
        self.workspace.init_submodules()
        make_checkout(self.repos / "other", origin="git@github.com:OpenTLV/other.git")
        selected = select_existing(self.plan())
        self.assertEqual(
            [checkout.path.name for checkout in selected.checkouts],
            [".github", "opentlv"],
        )

    def test_leaves_developer_checkouts_unchanged(self) -> None:
        paths = self.workspace.init_submodules()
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
        exclude = run_git("rev-parse", "--git-path", "info/exclude", cwd=work).strip()
        write_text(work / exclude, "*.log\n")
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
            selected = select_existing(self.plan())
        self.assertProblem(selected, ".github", "has uncommitted changes")
        self.assertProblem(selected, "opentlv", "not at the pinned commit")
        self.assertEqual(snapshot(self.base), before)
        self.assertEqual(
            set(commands),
            READ_ONLY_COMMANDS | {("ls-files",), ("status",)},
        )

    def test_checkout_at_another_revision_is_rejected_unchanged(self) -> None:
        paths = self.workspace.init_submodules()
        newer = self.push("opentlv", "newer\n")
        bare = self.remotes / "OpenTLV" / "opentlv.git"
        run_git("fetch", "--quiet", str(bare), "main", cwd=paths["opentlv"])
        run_git("checkout", "--quiet", "--detach", "FETCH_HEAD", cwd=paths["opentlv"])
        before = snapshot(self.base)
        selected = select_existing(self.plan())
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
        paths = self.workspace.init_submodules()
        write_text(paths["opentlv"] / "README.md", "unstaged\n")
        write_text(paths["opentlv"] / "untracked.txt", "untracked\n")
        # ignore = all hides the changes from git status in the host.
        self.assertEqual(run_git("status", "--porcelain", cwd=self.host), "")
        before = snapshot(self.base)
        selected = select_existing(self.plan())
        self.assertProblem(
            selected,
            "opentlv",
            "has uncommitted changes: 1 changed tracked path and 1 untracked path",
        )
        self.assertIsNone(selected.checkouts[0].problem)
        self.assertEqual(snapshot(self.base), before)

    def test_missing_checkout_is_reported_and_never_cloned(self) -> None:
        paths = self.workspace.init_submodules()
        missing = paths[".github"]
        remove_tree(missing)
        before = snapshot(self.base)
        selected = select_existing(self.plan())
        self.assertEqual(len(selected.checkouts), 2)
        problem = self.assertProblem(
            selected,
            ".github",
            "is not initialized",
            "never initializes",
            "git submodule update --init -- repos/.github",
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
        self.workspace.init_submodules()
        wrong = self.repos / "opentlv"
        run_git(
            "remote", "set-url", "origin", "git@github.com:Other/opentlv.git", cwd=wrong
        )
        before = snapshot(self.base)
        selected = select_existing(self.plan())
        self.assertProblem(
            selected,
            "opentlv",
            "identifies github.com/Other/opentlv, not github.com/OpenTLV/opentlv",
        )
        self.assertIsNone(selected.checkouts[0].problem)
        self.assertEqual(snapshot(self.base), before)

    def test_uninitialized_submodule_is_reported_and_never_initialized(self) -> None:
        self.workspace.init_submodules()
        run_git(
            "submodule", "deinit", "--quiet", "--force", "repos/.github", cwd=self.host
        )
        self.assertEqual(list((self.repos / ".github").iterdir()), [])
        before = snapshot(self.base)
        selected = select_existing(self.plan())
        self.assertProblem(
            selected,
            ".github",
            "is not initialized",
            "git submodule update --init -- repos/.github",
        )
        self.assertIsNone(selected.checkouts[1].problem)
        self.assertEqual(snapshot(self.base), before)

    def test_never_initialized_workspace_reports_every_submodule(self) -> None:
        selected = select_existing(self.plan())
        for name in (".github", "opentlv"):
            self.assertProblem(selected, name, "is not initialized")

    def test_directory_that_is_not_a_checkout_is_reported(self) -> None:
        self.workspace.init_submodules()
        run_git(
            "submodule", "deinit", "--quiet", "--force", "repos/.github", cwd=self.host
        )
        write_text(self.repos / ".github" / "stray.txt", "stray\n")
        selected = select_existing(self.plan())
        self.assertProblem(selected, ".github", "not the root of its own checkout")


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
            self.assertEqual(selected.diagnostics, ())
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
                self.assertEqual(selected.diagnostics, ())
        self.assertEqual(os.listdir(self.temporary), [])

    def test_leaves_developer_checkouts_and_remotes_unchanged(self) -> None:
        paths = self.workspace.init_submodules()
        write_text(paths["opentlv"] / "untracked.txt", "keep\n")
        self.push("opentlv", "newer\n")
        before = snapshot(self.base)
        with remote_checkouts(self.plan(), base=self.temporary) as selected:
            self.assertEqual(selected.diagnostics, ())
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
                self.assertEqual(selected.diagnostics, ())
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
            self.assertEqual(selected.diagnostics, ())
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
            self.repos / "opentlv", origin=remote_url(OPENTLV, Transport.SSH)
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
