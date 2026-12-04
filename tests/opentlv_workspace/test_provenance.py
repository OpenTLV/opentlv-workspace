# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from opentlv_workspace import provenance
from opentlv_workspace.bootstrap import HOST_SOURCE
from opentlv_workspace.diagnostics import Diagnostic
from opentlv_workspace.git import GitError
from opentlv_workspace.provenance import (
    SCHEMA,
    SCHEMA_VERSION,
    Evidence,
    EvidenceStatus,
    WorkspaceEvidence,
    build_report,
    collect_evidence,
    inspect_workspace,
    path_redactor,
    render_report,
    write_report,
)
from opentlv_workspace.remotes import Transport
from opentlv_workspace.selection import (
    TEMPORARY_SOURCE,
    IntegrationError,
    Scenario,
    remove_tree,
)
from opentlv_workspace.verification import Check
from tests.support import (
    SYSTEM_GIT,
    VALID_PINS,
    commit_all,
    isolate_git,
    make_checkout,
    make_pinned_workspace,
    manifest_text,
    report_violations,
    run_git,
    snapshot,
    write_text,
)

REPOSITORY_CHECKS = (
    "checkout",
    "origin",
    "revision",
    "hidden-changes",
    "clean-work-tree",
)
WORKSPACE_CHECKS = ("checkout", "revision", "hidden-changes", "clean-work-tree")
UNKNOWN_COMMIT = "3" * 40


def strings(value: object) -> list[str]:
    """Return every string in the JSON data ``value``, keys included."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for key, item in value.items() for text in [key, *strings(item)]]
    if isinstance(value, list):
        return [text for item in value for text in strings(item)]
    return []


def outcomes(
    *values: str, checks: tuple[str, ...] = REPOSITORY_CHECKS
) -> dict[str, str]:
    """Map ``checks`` to ``values``; missing trailing values are ``not-run``."""
    padded = [*values, *["not-run"] * (len(checks) - len(values))]
    return dict(zip(checks, padded, strict=True))


def head(path: Path) -> str:
    return run_git("rev-parse", "HEAD", cwd=path).strip()


@unittest.skipIf(SYSTEM_GIT is None, "Git is not installed")
class _ProvenanceTest(unittest.TestCase):
    """Fixture: a committed host that pins two fixture remotes."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        isolate_git(self, self.base, remotes=self.base / "remotes")
        assert SYSTEM_GIT is not None
        self.git = SYSTEM_GIT
        self.workspace = make_pinned_workspace(self.base)
        self.host = self.workspace.host
        self.revisions = self.workspace.revisions
        self.temporary = self.base / "temporary"
        self.temporary.mkdir()

    def collect(self, scenario: Scenario, **options: Any) -> Evidence:
        options.setdefault("git", self.git)
        options.setdefault("base", self.temporary)
        return collect_evidence(self.host, scenario, Transport.SSH, **options)

    def report(self, scenario: Scenario, **options: Any) -> dict[str, Any]:
        return self.build(self.collect(scenario, **options))

    def build(self, evidence: Evidence) -> dict[str, Any]:
        report = build_report(evidence)
        # Every report is plain JSON data in the documented format.
        self.assertEqual(json.loads(render_report(report)), report)
        self.assertEqual(report_violations(report), [])
        return report

    def entry(self, report: dict[str, Any], directory: str) -> dict[str, Any]:
        return next(
            item for item in report["repositories"] if item["directory"] == directory
        )

    def assertPassed(self, report: dict[str, Any], scenario: Scenario) -> None:
        self.assertEqual(
            report,
            {
                "schema": SCHEMA,
                "schema_version": SCHEMA_VERSION,
                "status": "passed",
                "scenario": scenario.value,
                "workspace": {
                    "revision": head(self.host),
                    "status": "verified",
                    "checks": outcomes(*["passed"] * 4, checks=WORKSPACE_CHECKS),
                    "problem": None,
                },
                "repositories": [
                    {
                        "directory": name,
                        "expected": {
                            "repository": f"github.com/OpenTLV/{name}",
                            "revision": self.revisions[name],
                        },
                        "actual": {
                            "repository": f"github.com/OpenTLV/{name}",
                            "revision": self.revisions[name],
                        },
                        "status": "verified",
                        "checks": outcomes(*["passed"] * 5),
                        "problem": None,
                    }
                    for name in (".github", "opentlv")
                ],
                "problems": [],
            },
        )

    def assertNoPaths(self, report: dict[str, Any]) -> None:
        """Fail if ``report`` holds an absolute path, a random name, or a secret.

        A path counts only as a whole path, so ``/tmp`` is found in
        ``/tmp/x`` but not in ``<temporary>/tmpx`` or ``/tmpx``. The random
        name of the test directory must not appear anywhere.
        """
        paths = [
            re.compile(rf"(?<![\w.>~-]){re.escape(form)}(?![\w.-])", re.IGNORECASE)
            for path in (self.base, Path(tempfile.gettempdir()), Path.home())
            for form in {str(path), str(path.resolve())}
        ]
        for value in strings(report):
            for pattern in paths:
                self.assertIsNone(pattern.search(value), value)
            self.assertNotIn(self.base.name, value)
            self.assertNotIn("secret", value)


class SiblingProvenanceTest(_ProvenanceTest):
    def test_verified_siblings_pass_with_their_revisions(self) -> None:
        self.workspace.make_siblings()
        evidence = self.collect(Scenario.SIBLING)
        self.assertTrue(evidence.passed, evidence.diagnostics)
        self.assertEqual(evidence.directory, self.workspace.parent)
        self.assertPassed(self.build(evidence), Scenario.SIBLING)

    def test_failed_checks_record_what_was_observed(self) -> None:
        paths = self.workspace.make_siblings()
        newer = commit_all_file(paths["opentlv"], "newer.txt")
        write_text(paths[".github"] / "untracked.txt", "untracked\n")
        before = snapshot(self.base)
        report = self.report(Scenario.SIBLING)
        self.assertEqual(snapshot(self.base), before)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["workspace"]["status"], "verified")

        github = self.entry(report, ".github")
        self.assertEqual(github["status"], "failed")
        self.assertEqual(
            github["actual"],
            {
                "repository": "github.com/OpenTLV/.github",
                "revision": self.revisions[".github"],
            },
        )
        self.assertEqual(github["checks"], outcomes(*["passed"] * 4, "failed"))
        self.assertIn("has uncommitted changes", github["problem"])

        opentlv = self.entry(report, "opentlv")
        self.assertEqual(opentlv["actual"]["revision"], newer)
        self.assertEqual(opentlv["expected"]["revision"], self.revisions["opentlv"])
        self.assertEqual(opentlv["checks"], outcomes("passed", "passed", "failed"))
        self.assertIn(f"is at {newer}, not at the pinned commit", opentlv["problem"])

        self.assertEqual(
            [(item["source"], item["location"]) for item in report["problems"]],
            [
                ("github.com/OpenTLV/.github", f"<checkouts>{os.sep}.github"),
                ("github.com/OpenTLV/opentlv", f"<checkouts>{os.sep}opentlv"),
            ],
        )
        self.assertEqual(
            [item["message"] for item in report["problems"]],
            [github["problem"], opentlv["problem"]],
        )
        self.assertNoPaths(report)

    def test_missing_evidence_is_not_reported_as_passed(self) -> None:
        paths = self.workspace.make_siblings()
        remove_tree(paths[".github"])
        report = self.report(Scenario.SIBLING)
        github = self.entry(report, ".github")
        self.assertEqual(github["status"], "failed")
        self.assertEqual(github["actual"], {"repository": None, "revision": None})
        self.assertEqual(github["checks"], outcomes("failed"))
        self.assertIn("is missing", github["problem"])
        self.assertEqual(self.entry(report, "opentlv")["status"], "verified")
        self.assertEqual(report["status"], "failed")

    def test_wrong_origin_records_the_repository_without_credentials(self) -> None:
        paths = self.workspace.make_siblings()
        run_git(
            "remote",
            "set-url",
            "origin",
            "https://secret@github.com/Fork/opentlv.git",
            cwd=paths["opentlv"],
        )
        report = self.report(Scenario.SIBLING)
        opentlv = self.entry(report, "opentlv")
        self.assertEqual(
            opentlv["actual"],
            {"repository": "github.com/Fork/opentlv", "revision": None},
        )
        self.assertEqual(opentlv["checks"], outcomes("passed", "failed"))
        self.assertNoPaths(report)

    def test_paths_in_messages_are_replaced(self) -> None:
        # The fix for a missing origin names the checkout path.
        paths = self.workspace.make_siblings()
        run_git("remote", "remove", "origin", cwd=paths["opentlv"])
        evidence = self.collect(Scenario.SIBLING)
        self.assertIn(str(paths["opentlv"]), str(evidence.diagnostics[0]))
        report = self.build(evidence)
        self.assertIn(
            f"git -C <checkouts>{os.sep}opentlv remote add origin",
            self.entry(report, "opentlv")["problem"],
        )
        self.assertNoPaths(report)

    def test_invalid_manifest_still_records_the_workspace(self) -> None:
        pins = [dict(item) for item in VALID_PINS]
        pins[1]["revision"] = "main"
        write_text(self.host / "integration.toml", manifest_text(pins))
        commit_all(self.host, "Pin a branch")
        report = self.report(Scenario.SIBLING)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["workspace"]["status"], "verified")
        self.assertEqual(report["workspace"]["revision"], head(self.host))
        self.assertEqual(report["repositories"], [])
        self.assertTrue(report["problems"])
        self.assertTrue(
            all(item["source"] == "integration.toml" for item in report["problems"]),
            report["problems"],
        )

    def test_missing_git_checks_nothing(self) -> None:
        evidence = collect_evidence(
            self.host, Scenario.SIBLING, git=None, search_path=""
        )
        self.assertFalse(evidence.passed)
        report = self.build(evidence)
        self.assertEqual(report["workspace"]["status"], "not-checked")
        self.assertIsNone(report["workspace"]["revision"])
        self.assertEqual(
            report["workspace"]["checks"], outcomes(checks=WORKSPACE_CHECKS)
        )
        self.assertEqual(report["repositories"], [])
        self.assertEqual([item["source"] for item in report["problems"]], ["git"])

    def test_dirty_workspace_fails_the_run(self) -> None:
        self.workspace.make_siblings()
        write_text(self.host / "scratch.txt", "scratch\n")
        report = self.report(Scenario.SIBLING)
        self.assertEqual(report["status"], "failed")
        workspace = report["workspace"]
        self.assertEqual(workspace["status"], "failed")
        self.assertEqual(workspace["revision"], head(self.host))
        self.assertEqual(
            workspace["checks"],
            outcomes("passed", "passed", "passed", "failed", checks=WORKSPACE_CHECKS),
        )
        self.assertEqual(
            report["problems"][0],
            {
                "source": HOST_SOURCE,
                "location": "<workspace>",
                "message": workspace["problem"],
            },
        )
        self.assertIn("scratch.txt", workspace["problem"])
        self.assertTrue(
            all(item["status"] == "verified" for item in report["repositories"])
        )


class RemoteProvenanceTest(_ProvenanceTest):
    def test_verified_remote_checkouts_pass_with_their_revisions(self) -> None:
        before = snapshot(self.workspace.parent)
        evidence = self.collect(Scenario.REMOTE)
        self.assertTrue(evidence.passed, evidence.diagnostics)
        self.assertPassed(self.build(evidence), Scenario.REMOTE)
        self.assertEqual(os.listdir(self.temporary), [])
        self.assertEqual(snapshot(self.workspace.parent), before)

    def test_reports_are_deterministic(self) -> None:
        first = render_report(self.report(Scenario.REMOTE))
        second = render_report(self.report(Scenario.REMOTE))
        self.assertEqual(first, second)

    def test_failed_checkout_records_no_evidence(self) -> None:
        pins = [dict(item) for item in VALID_PINS]
        pins[0]["revision"] = self.revisions[".github"]
        pins[1]["revision"] = UNKNOWN_COMMIT
        write_text(self.host / "integration.toml", manifest_text(pins))
        commit_all(self.host, "Pin an unknown commit")
        report = self.report(Scenario.REMOTE)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(self.entry(report, ".github")["status"], "verified")
        opentlv = self.entry(report, "opentlv")
        self.assertEqual(opentlv["status"], "failed")
        self.assertEqual(opentlv["actual"], {"repository": None, "revision": None})
        self.assertEqual(opentlv["checks"], outcomes())
        self.assertIn("git fetch failed", opentlv["problem"])
        self.assertEqual(
            report["problems"][0]["location"], f"<checkouts>{os.sep}opentlv"
        )
        self.assertNoPaths(report)

    def test_temporary_directory_that_cannot_be_created(self) -> None:
        blocker = self.base / "file"
        write_text(blocker, "not a directory\n")
        report = self.report(Scenario.REMOTE, base=blocker)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(
            [item["status"] for item in report["repositories"]],
            ["not-checked", "not-checked"],
        )
        for item in report["repositories"]:
            self.assertEqual(item["checks"], outcomes())
            self.assertIsNone(item["problem"])
        self.assertEqual(
            [(item["source"], item["location"]) for item in report["problems"]],
            [(TEMPORARY_SOURCE, "<temporary>")],
        )
        self.assertNoPaths(report)

    def test_temporary_directory_failure_is_reported_deterministically(
        self,
    ) -> None:
        # The chosen directories differ only in random names, which the
        # report must not contain.
        rendered = []
        for _ in range(2):
            blocker = Path(tempfile.mkdtemp(dir=self.base)) / "file"
            write_text(blocker, "not a directory\n")
            rendered.append(render_report(self.report(Scenario.REMOTE, base=blocker)))
        self.assertEqual(rendered[0], rendered[1])

    def test_cleanup_failure_fails_a_verified_run(self) -> None:
        error = IntegrationError(
            [Diagnostic(TEMPORARY_SOURCE, "somewhere", "cannot be removed")]
        )
        with mock.patch("opentlv_workspace.selection.remove_tree", side_effect=error):
            evidence = self.collect(Scenario.REMOTE)
        for item in os.listdir(self.temporary):
            remove_tree(self.temporary / item)
        self.assertFalse(evidence.passed)
        report = self.build(evidence)
        self.assertEqual(
            [item["status"] for item in report["repositories"]],
            ["verified", "verified"],
        )
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["problems"][-1]["source"], TEMPORARY_SOURCE)


@unittest.skipIf(SYSTEM_GIT is None, "Git is not installed")
class InspectWorkspaceTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        isolate_git(self, self.base)
        assert SYSTEM_GIT is not None
        self.git = SYSTEM_GIT
        self.root = make_checkout(self.base / "workspace")

    def inspect(self, root: Path | None = None) -> WorkspaceEvidence:
        return inspect_workspace(root or self.root, self.git)

    def assertFailed(
        self, check: Check, *fragments: str, root: Path | None = None
    ) -> WorkspaceEvidence:
        result = self.inspect(root)
        self.assertIs(result.status, EvidenceStatus.FAILED)
        self.assertIs(result.failed, check)
        assert result.problem is not None
        for fragment in fragments:
            self.assertIn(fragment, result.problem)
        return result

    def test_clean_checkout_records_its_revision(self) -> None:
        write_text(self.root / ".gitignore", "build/\n")
        commit_all(self.root, "Ignore build output")
        (self.root / "build").mkdir()
        write_text(self.root / "build" / "report.json", "{}\n")
        result = self.inspect()
        self.assertIs(result.status, EvidenceStatus.VERIFIED)
        self.assertEqual(result.revision, head(self.root))
        self.assertIsNone(result.problem)

    def test_directory_that_is_not_a_checkout(self) -> None:
        plain = self.base / "plain"
        plain.mkdir()
        result = self.assertFailed(
            Check.CHECKOUT,
            "is not a Git checkout",
            "clone of the workspace",
            root=plain,
        )
        self.assertIsNone(result.revision)

    def test_directory_inside_a_checkout(self) -> None:
        inner = self.root / "scripts"
        inner.mkdir()
        self.assertFailed(
            Check.CHECKOUT, "not the root of its Git checkout", root=inner
        )

    def test_checkout_without_a_commit(self) -> None:
        empty = make_checkout(self.base / "empty", commit=False)
        self.assertFailed(Check.REVISION, "has no commit checked out", root=empty)

    def test_hidden_changes(self) -> None:
        run_git("update-index", "--skip-worktree", "README.md", cwd=self.root)
        result = self.assertFailed(Check.HIDDEN_CHANGES, "skip-worktree")
        self.assertEqual(result.revision, head(self.root))

    def test_uncommitted_changes(self) -> None:
        write_text(self.root / "README.md", "changed\n")
        result = self.assertFailed(
            Check.CLEAN_WORK_TREE,
            "has uncommitted changes",
            "the workspace revision does not identify them",
        )
        self.assertEqual(result.revision, head(self.root))

    def test_git_failure_fails_closed(self) -> None:
        with mock.patch.object(
            provenance, "query_git", side_effect=GitError("git rev-parse timed out")
        ):
            self.assertFailed(Check.CHECKOUT, "cannot be verified with Git")

    def test_is_read_only(self) -> None:
        write_text(self.root / "README.md", "changed\n")
        before = snapshot(self.base)
        self.inspect()
        self.assertEqual(snapshot(self.base), before)


class PathRedactorTest(unittest.TestCase):
    def evidence(
        self, host: Path, directory: Path | None, temporary: Path | None = None
    ) -> Evidence:
        return Evidence(
            Scenario.SIBLING,
            host,
            None,
            WorkspaceEvidence(checked=False),
            (),
            (),
            directory,
            (),
            temporary,
        )

    def test_replaces_a_chosen_temporary_directory_as_a_whole(self) -> None:
        base = Path(tempfile.gettempdir()).resolve() / "redaction"
        chosen = base / "tmprb45o35w" / "file"
        redact = path_redactor(self.evidence(base / "host", None, chosen))
        self.assertEqual(
            redact(f"{chosen}: cannot be created"), "<temporary>: cannot be created"
        )
        self.assertEqual(
            redact(str(chosen / "opentlv-integration-x1y2")),
            f"<temporary>{os.sep}opentlv-integration-x1y2",
        )

    def test_replaces_the_paths_of_the_run_longest_first(self) -> None:
        base = Path(tempfile.gettempdir()).resolve() / "redaction"
        redact = path_redactor(self.evidence(base / "parent" / "host", base / "parent"))
        self.assertEqual(
            redact(f"{base / 'parent' / 'host'}: {base / 'parent' / 'opentlv'}"),
            f"<workspace>: <checkouts>{os.sep}opentlv",
        )
        self.assertEqual(
            redact(str(base / "other")), f"<temporary>{os.sep}redaction{os.sep}other"
        )
        self.assertEqual(redact(str(Path.home().resolve() / "x")), f"~{os.sep}x")

    def test_does_not_replace_a_longer_name(self) -> None:
        base = Path(tempfile.gettempdir()).resolve() / "redaction"
        redact = path_redactor(self.evidence(base / "host", base / "parent"))
        self.assertEqual(
            redact(f"{base / 'parent-2'}"),
            f"<temporary>{os.sep}redaction{os.sep}parent-2",
        )

    def test_never_replaces_a_root(self) -> None:
        root = Path(Path.cwd().anchor)
        redact = path_redactor(self.evidence(root, root))
        self.assertEqual(redact("no paths here"), "no paths here")

    def test_case_matters_only_where_paths_are_case_sensitive(self) -> None:
        base = Path("/") / "Work" / "redaction"
        redact = path_redactor(self.evidence(base / "host", base / "parent"))
        text = str(base / "host").upper()
        if sys.platform == "win32":
            self.assertEqual(redact(text), "<workspace>")
        else:
            self.assertEqual(redact(text), text)


class WriteReportTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()

    def test_creates_directories_and_replaces_an_existing_report(self) -> None:
        path = self.base / "build" / "integration" / "sibling.json"
        write_report(path, {"status": "failed"})
        write_report(path, {"status": "passed", "name": "é"})
        self.assertEqual(
            path.read_bytes(),
            b'{\n  "status": "passed",\n  "name": "\xc3\xa9"\n}\n',
        )
        self.assertEqual(os.listdir(path.parent), ["sibling.json"])

    def test_failure_leaves_no_partial_file(self) -> None:
        path = self.base / "report.json"
        path.mkdir()
        with self.assertRaises(OSError):
            write_report(path, {"status": "passed"})
        self.assertEqual(os.listdir(self.base), ["report.json"])
        self.assertTrue(path.is_dir())


def commit_all_file(path: Path, name: str) -> str:
    """Add the file ``name`` to the checkout ``path``, commit it, return the SHA."""
    write_text(path / name, f"{name}\n")
    return commit_all(path, f"Add {name}")


if __name__ == "__main__":
    unittest.main()
