# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Generate and verify release snapshots of fixture candidate checkouts."""

from __future__ import annotations

import copy
import hashlib
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from typing import Any

from opentlv_workspace.diagnostics import Diagnostic
from opentlv_workspace.full_report import build_full_report
from opentlv_workspace.provenance import render_report
from opentlv_workspace.remotes import Transport
from opentlv_workspace.selection import Scenario
from opentlv_workspace.snapshot import (
    differences,
    evidence_problems,
    generate_snapshot,
    read_evidence,
    render_snapshot,
    verify_snapshot,
)
from tests.opentlv_workspace.test_full_integration import (
    PINS,
    WORKSPACE_REVISION,
    FakeCheckTest,
    failed,
    passed,
)
from tests.support import (
    SYSTEM_GIT,
    commit_all,
    full_report_violations,
    isolate_git,
    make_host,
    manifest_text,
    run_git,
    snapshot,
    write_text,
)

GITHUB, CORE = (pin[2] for pin in PINS)
OTHER = "c" * 40


def full_evidence(
    revision: str,
    *,
    smoke: str | None = "remote",
    system: str | None = "Linux",
    machine: str | None = "x86_64",
) -> dict[str, Any]:
    """Return a passed aggregated report of ``revision`` and :data:`PINS`.

    It is written out from docs/integration.md instead of built by the code,
    so a change to the documented format fails the tests.
    """
    runtime = smoke is not None
    return {
        "schema": "opentlv-full-integration",
        "schema_version": 1,
        "status": "passed",
        "workspace": {"revision": revision},
        "options": {"transport": "https", "core_smoke": smoke},
        "platform": {"system": system, "machine": machine, "python": "3.11.9"},
        "runs": [
            {
                "name": "sibling",
                "scope": "checkout-provenance",
                "scenario": "sibling",
                "outcome": "passed",
                "exit_status": 0,
                "report": "sibling.json",
            },
            {
                "name": "remote",
                "scope": "checkout-provenance",
                "scenario": "remote",
                "outcome": "passed",
                "exit_status": 0,
                "report": "remote.json",
            },
            {
                "name": "core-smoke",
                "scope": "core-runtime",
                "scenario": smoke,
                "outcome": "passed" if runtime else "not-requested",
                "exit_status": 0 if runtime else None,
                "report": "core-smoke/report.json" if runtime else None,
            },
        ],
        "repositories": [
            {
                "directory": ".github",
                "repository": "github.com/OpenTLV/.github",
                "revision": GITHUB,
                "actual": {"sibling": GITHUB, "remote": GITHUB, "core-smoke": None},
                "verified_in": ["sibling", "remote"],
                "contract": "none",
                "coverage": "checkout-only",
            },
            {
                "directory": "opentlv",
                "repository": "github.com/OpenTLV/opentlv",
                "revision": CORE,
                "actual": {
                    "sibling": CORE,
                    "remote": CORE,
                    "core-smoke": CORE if runtime else None,
                },
                "verified_in": ["sibling", "remote"],
                "contract": "core-smoke",
                "coverage": "runtime" if runtime else "checkout-only",
            },
        ],
        "durations_ms": {
            "sibling": 412,
            "remote": 2871,
            "core-smoke": 655 if runtime else None,
            "total": 3964,
        },
        "problems": [],
    }


class FullEvidenceFixtureTest(unittest.TestCase):
    def test_fixture_follows_the_documented_aggregated_report(self) -> None:
        for smoke in ("remote", None):
            with self.subTest(smoke=smoke):
                report = full_evidence(WORKSPACE_REVISION, smoke=smoke)
                self.assertEqual(full_report_violations(report), [])


class DifferencesTest(unittest.TestCase):
    def test_equal_values_have_no_difference(self) -> None:
        value = {"a": [1, {"b": None}], "c": "x"}
        self.assertEqual(differences(copy.deepcopy(value), value), [])

    def test_names_each_difference_by_its_path(self) -> None:
        self.assertEqual(
            differences({"a": [1, {"b": 2}], "c": "y"}, {"a": [1, {"b": 3}], "c": "x"}),
            ["a[1].b is 2, not 3", 'c is "y", not "x"'],
        )

    def test_json_types_must_match(self) -> None:
        self.assertEqual(differences(True, 1, "status"), ["status is true, not 1"])
        self.assertEqual(differences(0, False, "x"), ["x is 0, not false"])
        self.assertEqual(differences(1.0, 1, "x"), ["x is 1.0, not 1"])

    def test_keys_order_and_lengths_must_match(self) -> None:
        self.assertEqual(
            differences({"b": 1, "a": 2}, {"a": 2, "b": 1}),
            ["the document has the keys ['b', 'a'], not ['a', 'b']"],
        )
        self.assertEqual(differences([1], [1, 2], "x"), ["x has 1 entries, not 2"])
        self.assertEqual(differences("x", {}, "x"), ['x is "x", not an object'])
        self.assertEqual(differences({}, [], "x"), ["x is {}, not an array"])


class EvidenceProblemsTest(unittest.TestCase):
    def problems(self, report: dict[str, Any]) -> list[str]:
        return evidence_problems(report, PINS, WORKSPACE_REVISION)

    def test_passed_report_with_and_without_smoke_is_accepted(self) -> None:
        for smoke in ("remote", "sibling", None):
            with self.subTest(smoke=smoke):
                report = full_evidence(WORKSPACE_REVISION, smoke=smoke)
                self.assertEqual(self.problems(report), [])

    def test_any_platform_transport_and_durations_are_accepted(self) -> None:
        report = full_evidence(WORKSPACE_REVISION, system=None, machine=None)
        report["options"]["transport"] = "ssh"
        report["durations_ms"] = {
            "sibling": None,
            "remote": 0,
            "core-smoke": 1,
            "total": 7,
        }
        self.assertEqual(self.problems(report), [])

    def test_untrustworthy_reports_are_rejected(self) -> None:
        cases: dict[str, tuple[str, Any]] = {
            "failed": (
                "says 'failed', not 'passed'",
                lambda r: r.update(status="failed"),
            ),
            "other workspace revision": (
                f'workspace.revision is "{OTHER}", not "{WORKSPACE_REVISION}"',
                lambda r: r["workspace"].update(revision=OTHER),
            ),
            "no workspace revision": (
                f'workspace.revision is null, not "{WORKSPACE_REVISION}"',
                lambda r: r["workspace"].update(revision=None),
            ),
            "tampered pin": (
                f'repositories[1].revision is "{OTHER}", not "{CORE}"',
                lambda r: r["repositories"][1].update(revision=OTHER),
            ),
            "other actual revision": (
                f'repositories[0].actual.remote is "{OTHER}", not "{GITHUB}"',
                lambda r: r["repositories"][0]["actual"].update(remote=OTHER),
            ),
            "missing repository": (
                "repositories has 1 entries, not 2",
                lambda r: r["repositories"].pop(0),
            ),
            "repeated repository": (
                "repositories has 3 entries, not 2",
                lambda r: r["repositories"].append(r["repositories"][1]),
            ),
            "repositories out of order": (
                'repositories[0].directory is "opentlv", not ".github"',
                lambda r: r["repositories"].reverse(),
            ),
            "verified in one scenario": (
                "repositories[0].verified_in has 1 entries, not 2",
                lambda r: r["repositories"][0].update(verified_in=["sibling"]),
            ),
            "incomplete coverage": (
                'repositories[1].coverage is "incomplete", not "runtime"',
                lambda r: r["repositories"][1].update(coverage="incomplete"),
            ),
            "unknown contract": (
                'repositories[0].contract is null, not "none"',
                lambda r: r["repositories"][0].update(contract=None),
            ),
            "rejected scenario": (
                'runs[0].outcome is "rejected", not "passed"',
                lambda r: r["runs"][0].update(outcome="rejected"),
            ),
            "failed smoke": (
                'runs[2].outcome is "failed", not "passed"',
                lambda r: r["runs"][2].update(outcome="failed"),
            ),
            "exit status as boolean": (
                "runs[1].exit_status is false, not 0",
                lambda r: r["runs"][1].update(exit_status=False),
            ),
            "listed problem": (
                "problems has 1 entries, not 0",
                lambda r: r["problems"].append(
                    {"run": None, "source": "x", "location": None, "message": "y"}
                ),
            ),
            "other schema": (
                "is not an opentlv-full-integration report of version 1",
                lambda r: r.update(schema="opentlv-integration-provenance"),
            ),
            "version as boolean": (
                "is not an opentlv-full-integration report of version 1",
                lambda r: r.update(schema_version=True),
            ),
            "unknown key": (
                "has the keys",
                lambda r: r.update(extra=1),
            ),
            "missing key": (
                "has the keys",
                lambda r: r.pop("durations_ms"),
            ),
            "unknown transport": (
                'options.transport is "ftp", not "https"',
                lambda r: r["options"].update(transport="ftp"),
            ),
            "unknown smoke scenario": (
                'options.core_smoke is "both", not null',
                lambda r: r["options"].update(core_smoke="both"),
            ),
            "malformed platform": (
                "platform must be an object",
                lambda r: r["platform"].update(python=None),
            ),
            "negative duration": (
                "durations_ms must be an object",
                lambda r: r["durations_ms"].update(sibling=-1),
            ),
            "no total duration": (
                "durations_ms must be an object",
                lambda r: r["durations_ms"].update(total=None),
            ),
        }
        for name, (fragment, change) in cases.items():
            with self.subTest(name):
                report = full_evidence(WORKSPACE_REVISION)
                change(report)
                problems = self.problems(report)
                self.assertTrue(
                    any(fragment in item for item in problems), (fragment, problems)
                )

    def test_report_for_other_pins_is_rejected(self) -> None:
        pins = (PINS[0], (PINS[1][0], PINS[1][1], OTHER))
        problems = evidence_problems(
            full_evidence(WORKSPACE_REVISION), pins, WORKSPACE_REVISION
        )
        self.assertIn(f'repositories[1].revision is "{CORE}", not "{OTHER}"', problems)


class AggregatedReportCompatibilityTest(FakeCheckTest):
    """The reports that full integration writes are judged as documented."""

    def aggregate(self, **options: Any) -> dict[str, Any]:
        result = self.run_all(**options)
        report = build_full_report(result, self.root, self.output, Transport.SSH)
        # The snapshot reads what was written, not the Python objects.
        loaded: dict[str, Any] = json.loads(render_report(report))
        return loaded

    def test_passed_runs_are_accepted(self) -> None:
        for smoke in (None, Scenario.REMOTE):
            with self.subTest(smoke=smoke):
                report = self.aggregate(core_smoke=smoke)
                self.assertEqual(report["status"], "passed")
                self.assertEqual(
                    evidence_problems(report, PINS, WORKSPACE_REVISION), []
                )

    def test_failed_run_is_rejected(self) -> None:
        self.behave(sibling=failed(Scenario.SIBLING), remote=passed(Scenario.REMOTE))
        problems = evidence_problems(self.aggregate(), PINS, WORKSPACE_REVISION)
        self.assertIn("says 'failed', not 'passed'", problems[0])


class ReadEvidenceTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)

    def test_digest_names_the_bytes_that_were_read(self) -> None:
        path = self.base / "full-integration.json"
        data = render_report(full_evidence(WORKSPACE_REVISION)).encode("utf-8")
        path.write_bytes(data)
        item, problem = read_evidence(path)
        self.assertIsNone(problem)
        assert item is not None
        self.assertEqual(item.digest, hashlib.sha256(data).hexdigest())
        self.assertEqual(item.report, full_evidence(WORKSPACE_REVISION))

    def test_unreadable_or_malformed_files_are_rejected(self) -> None:
        cases = {
            "missing": (None, "cannot be read"),
            "not json": (b"{", "is not UTF-8 encoded JSON"),
            "not utf-8": (b'{"a": "\xff"}', "is not UTF-8 encoded JSON"),
            "array": (b"[]", "is not a JSON object"),
            "repeated key": (
                b'{"status": "failed", "status": "passed"}',
                "is not valid JSON: it repeats the key 'status'",
            ),
            "NaN": (b'{"total": NaN}', "it contains NaN, which is not a JSON number"),
        }
        for name, (data, fragment) in cases.items():
            with self.subTest(name):
                path = self.base / f"{name}.json"
                if data is not None:
                    path.write_bytes(data)
                item, problem = read_evidence(path)
                self.assertIsNone(item)
                self.assertIn(fragment, str(problem))


@unittest.skipIf(SYSTEM_GIT is None, "Git is not installed")
class CandidateTest(unittest.TestCase):
    """A committed candidate checkout and passed evidence of its revision."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        isolate_git(self, self.base)
        self.host = self.make_candidate(self.base / "candidate")
        self.revision = run_git("rev-parse", "HEAD", cwd=self.host).strip()
        self.linux = self.write_evidence("linux.json")
        self.windows = self.write_evidence(
            "windows.json", system="Windows", machine="AMD64"
        )
        self.macos = self.write_evidence(
            "macos.json", smoke=None, system="Darwin", machine="arm64"
        )

    def make_candidate(self, parent: Path) -> Path:
        """Create a committed host checkout that pins :data:`PINS`."""
        host = make_host(parent)
        write_text(host / ".gitignore", "build/\n")
        run_git("init", "--quiet", "--initial-branch=main", cwd=host)
        commit_all(host, "Add the candidate")
        return host

    def write_evidence(
        self, name: str, revision: str | None = None, **options: Any
    ) -> Path:
        report = full_evidence(revision or self.revision, **options)
        path = self.base / "evidence" / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(render_report(report).encode("utf-8"))
        return path

    def generate(self, *evidence: Path, **options: Any) -> dict[str, Any]:
        result = generate_snapshot(self.host, evidence, **options)
        self.assertEqual(result.diagnostics, ())
        assert result.snapshot is not None
        return result.snapshot

    def diagnostics(self, *evidence: Path, **options: Any) -> list[str]:
        """Generate a failing snapshot and return its diagnostics as text."""
        before = snapshot(self.host)
        result = generate_snapshot(self.host, evidence, **options)
        self.assertIsNone(result.snapshot)
        self.assertNotEqual(result.diagnostics, ())
        self.assertEqual(snapshot(self.host), before)
        return [str(item) for item in result.diagnostics]

    def digest(self, path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest()


class GenerateSnapshotTest(CandidateTest):
    def test_snapshot_binds_candidate_pins_and_evidence(self) -> None:
        before = snapshot(self.host)
        snapshot_ = self.generate(self.linux, self.macos)
        self.assertEqual(snapshot(self.host), before)
        self.assertEqual(
            snapshot_,
            {
                "schema": "opentlv-workspace-release-snapshot",
                "schema_version": 1,
                "workspace": {
                    "repository": "github.com/OpenTLV/opentlv-workspace",
                    "revision": self.revision,
                },
                "repositories": [
                    {
                        "directory": ".github",
                        "repository": "github.com/OpenTLV/.github",
                        "revision": GITHUB,
                    },
                    {
                        "directory": "opentlv",
                        "repository": "github.com/OpenTLV/opentlv",
                        "revision": CORE,
                    },
                ],
                "evidence": [
                    {
                        "sha256": self.digest(self.macos),
                        "schema": "opentlv-full-integration",
                        "schema_version": 1,
                        "status": "passed",
                        "platform": {
                            "system": "Darwin",
                            "machine": "arm64",
                            "python": "3.11.9",
                        },
                        "options": {"transport": "https", "core_smoke": None},
                        "runs": {
                            "sibling": "passed",
                            "remote": "passed",
                            "core-smoke": "not-requested",
                        },
                        "coverage": {
                            ".github": "checkout-only",
                            "opentlv": "checkout-only",
                        },
                    },
                    {
                        "sha256": self.digest(self.linux),
                        "schema": "opentlv-full-integration",
                        "schema_version": 1,
                        "status": "passed",
                        "platform": {
                            "system": "Linux",
                            "machine": "x86_64",
                            "python": "3.11.9",
                        },
                        "options": {"transport": "https", "core_smoke": "remote"},
                        "runs": {
                            "sibling": "passed",
                            "remote": "passed",
                            "core-smoke": "passed",
                        },
                        "coverage": {
                            ".github": "checkout-only",
                            "opentlv": "runtime",
                        },
                    },
                ],
            },
        )

    def test_same_candidate_and_evidence_give_the_same_bytes(self) -> None:
        first = render_snapshot(self.generate(self.linux, self.windows, self.macos))
        # Again, in another order, with the expected revision, and from a
        # clone of the candidate in another directory.
        again = render_snapshot(
            self.generate(self.macos, self.windows, self.linux, revision=self.revision)
        )
        clone = self.base / "elsewhere" / "workspace"
        run_git("clone", "--quiet", str(self.host), str(clone), cwd=self.base)
        result = generate_snapshot(clone, (self.windows, self.linux, self.macos))
        assert result.snapshot is not None
        self.assertEqual(again, first)
        self.assertEqual(render_snapshot(result.snapshot), first)
        self.assertNotIn(str(self.base), first)
        self.assertNotIn("durations_ms", first)

    def test_new_evidence_of_the_same_candidate_changes_only_the_digest(
        self,
    ) -> None:
        first = self.generate(self.linux)
        report = json.loads(self.linux.read_text("utf-8"))
        report["durations_ms"]["total"] += 1
        write_text(self.linux, render_report(report))
        second = self.generate(self.linux)
        self.assertEqual(
            differences(second, first),
            [
                f'evidence[0].sha256 is "{self.digest(self.linux)}", '
                f'not "{first["evidence"][0]["sha256"]}"'
            ],
        )

    def test_wrong_candidate_revision_fails(self) -> None:
        problems = self.diagnostics(self.linux, revision=OTHER)
        self.assertEqual(
            problems,
            [
                f"host checkout: {self.host}: is at {self.revision}, not at the "
                f"candidate revision {OTHER}; check out the candidate commit"
            ],
        )

    def test_evidence_of_another_revision_fails(self) -> None:
        other = self.write_evidence("other.json", OTHER)
        problems = self.diagnostics(self.linux, other)
        self.assertEqual(
            problems,
            [f'{other}: workspace.revision is "{OTHER}", not "{self.revision}"'],
        )

    def test_candidate_with_changes_fails(self) -> None:
        write_text(self.host / "untracked.txt", "x\n")
        problems = self.diagnostics(self.linux)
        self.assertEqual(len(problems), 1)
        self.assertIn("host checkout", problems[0])
        self.assertIn("untracked.txt", problems[0])

    def test_tampered_candidate_pins_fail(self) -> None:
        pins = [
            {"host": "github.com", "owner": "OpenTLV", "name": ".github"},
            {"host": "github.com", "owner": "OpenTLV", "name": "opentlv"},
        ]
        pins[0]["revision"] = GITHUB
        pins[1]["revision"] = OTHER
        write_text(self.host / "integration.toml", manifest_text(pins))
        revision = commit_all(self.host, "Change the Core pin")
        evidence = self.write_evidence("tampered.json", revision)
        problems = self.diagnostics(evidence)
        # The evidence verified the old pin, so it differs in every place
        # that records the Core revision.
        keys = ("revision", "actual.sibling", "actual.remote", "actual.core-smoke")
        self.assertEqual(
            problems,
            [
                f'{evidence}: repositories[1].{key} is "{CORE}", not "{OTHER}"'
                for key in keys
            ],
        )

    def test_invalid_manifest_fails(self) -> None:
        pins = [
            {"host": "github.com", "owner": "OpenTLV", "name": ".github"},
            {"host": "github.com", "owner": "OpenTLV", "name": "opentlv"},
        ]
        pins[0]["revision"] = GITHUB
        pins[1]["revision"] = "main"
        write_text(self.host / "integration.toml", manifest_text(pins))
        commit_all(self.host, "Pin a branch")
        problems = self.diagnostics(self.linux)
        self.assertTrue(problems)
        self.assertTrue(all(item.startswith("pins: ") for item in problems))
        self.assertIn("is a branch, tag", problems[0])

    def test_missing_repeated_and_ambiguous_evidence_fail(self) -> None:
        self.assertEqual(
            self.diagnostics(),
            [
                "evidence: no Full integration report was given; a snapshot "
                "needs at least one"
            ],
        )
        self.assertEqual(
            self.diagnostics(self.linux, self.linux),
            [
                f"{self.linux}: has the same content as {self.linux}; give each "
                "report once"
            ],
        )
        copy_ = self.base / "evidence" / "copy.json"
        shutil.copyfile(self.linux, copy_)
        self.assertIn("has the same content as", self.diagnostics(self.linux, copy_)[0])
        second = self.write_evidence("linux-ssh.json", smoke=None)
        self.assertEqual(
            self.diagnostics(self.linux, second),
            [
                f"{second}: records the same platform (Linux, x86_64) as "
                f"{self.linux}; give one report per platform"
            ],
        )
        missing = self.base / "evidence" / "missing.json"
        self.assertIn("cannot be read", self.diagnostics(self.linux, missing)[0])

    def test_no_git_fails(self) -> None:
        problems = self.diagnostics(self.linux, search_path="")
        self.assertTrue(problems[0].startswith("git: "), problems)

    def test_ignored_or_outside_output_is_accepted(self) -> None:
        for output in (
            self.host / "build" / "release" / "snapshot.json",
            self.base / "release" / "snapshot.json",
        ):
            with self.subTest(output=output):
                self.generate(self.linux, output=output)

    def test_output_that_would_change_checkout_or_evidence_fails(self) -> None:
        # A file that Git tracks although it is in the ignored directory.
        (self.host / "build").mkdir()
        write_text(self.host / "build" / "tracked.json", "{}\n")
        run_git("add", "--force", "build/tracked.json", cwd=self.host)
        self.revision = commit_all(self.host, "Track a file in build")
        self.linux = self.write_evidence("linux.json")
        checkout = (
            "is in the candidate checkout at a path that Git does not ignore, "
            "so writing the snapshot would change the checkout; write it under "
            "an ignored directory such as build/, or outside the checkout"
        )
        cases = {
            "tracked manifest": (self.host / "integration.toml", checkout),
            "untracked file": (self.host / "README.md", checkout),
            "tracked file in build": (self.host / "build" / "tracked.json", checkout),
            "Git directory": (self.host / ".git" / "snapshot.json", checkout),
            "the checkout": (self.host, checkout),
            "through a parent": (
                self.host / "build" / ".." / "integration.toml",
                checkout,
            ),
            "evidence": (
                self.linux,
                f"is the evidence {self.linux}; write the snapshot to another file",
            ),
        }
        for name, (output, message) in cases.items():
            with self.subTest(name):
                problems = self.diagnostics(self.linux, output=output)
                self.assertEqual(problems, [f"output: {output}: {message}"])


class VerifySnapshotTest(CandidateTest):
    def setUp(self) -> None:
        super().setUp()
        self.path = self.base / "release" / "snapshot.json"
        self.path.parent.mkdir()
        self.expected = self.generate(self.linux, self.windows)
        self.write(self.expected)

    def write(self, value: dict[str, Any]) -> None:
        self.path.write_bytes(render_snapshot(value).encode("utf-8"))

    def verify(self, *evidence: Path, **options: Any) -> list[Diagnostic]:
        if not evidence:
            evidence = (self.windows, self.linux)
        before = snapshot(self.host)
        result, problems = verify_snapshot(self.path, self.host, evidence, **options)
        self.assertEqual(snapshot(self.host), before)
        return [*result.diagnostics, *problems]

    def test_generated_snapshot_is_verified(self) -> None:
        self.assertEqual(self.verify(), [])
        self.assertEqual(self.verify(revision=self.revision), [])

    def test_tampered_snapshot_fails(self) -> None:
        cases: dict[str, tuple[str, Any]] = {
            "pin": (
                f'repositories[1].revision is "{OTHER}", not "{CORE}"',
                lambda s: s["repositories"][1].update(revision=OTHER),
            ),
            "workspace revision": (
                f'workspace.revision is "{OTHER}", not "{self.revision}"',
                lambda s: s["workspace"].update(revision=OTHER),
            ),
            "missing pin": (
                "repositories has 1 entries, not 2",
                lambda s: s["repositories"].pop(),
            ),
            "evidence digest": (
                f'evidence[0].sha256 is "{OTHER[:32] * 2}"',
                lambda s: s["evidence"][0].update(sha256=OTHER[:32] * 2),
            ),
            "dropped evidence": (
                "evidence has 1 entries, not 2",
                lambda s: s["evidence"].pop(),
            ),
            "coverage": (
                'evidence[1].coverage.opentlv is "checkout-only", not "runtime"',
                lambda s: s["evidence"][1]["coverage"].update(opentlv="checkout-only"),
            ),
            "unknown key": (
                "the document has the keys",
                lambda s: s.update(extra=None),
            ),
        }
        for name, (fragment, change) in cases.items():
            with self.subTest(name):
                value = copy.deepcopy(self.expected)
                change(value)
                self.write(value)
                problems = self.verify()
                self.assertEqual(len(problems), 1, problems)
                self.assertEqual(problems[0].source, str(self.path))
                self.assertIn(fragment, problems[0].message)

    def test_snapshot_of_other_evidence_fails(self) -> None:
        problems = self.verify(self.linux)
        self.assertEqual(
            [item.message for item in problems], ["evidence has 2 entries, not 1"]
        )
        report = json.loads(self.linux.read_text("utf-8"))
        report["platform"]["python"] = "3.11.10"
        write_text(self.linux, render_report(report))
        problems = self.verify()
        self.assertEqual(len(problems), 2, problems)
        # Linux sorts before Windows.
        self.assertIn("evidence[0].sha256", problems[0].message)
        self.assertIn('evidence[0].platform.python is "3.11.9"', problems[1].message)

    def test_moved_candidate_fails(self) -> None:
        write_text(self.host / "README.md", "New\n")
        revision = commit_all(self.host, "Move the candidate")
        problems = [str(item) for item in self.verify()]
        self.assertEqual(
            problems,
            [
                f'{self.windows}: workspace.revision is "{self.revision}", '
                f'not "{revision}"',
                f'{self.linux}: workspace.revision is "{self.revision}", '
                f'not "{revision}"',
            ],
        )

    def test_malformed_snapshot_fails(self) -> None:
        canonical = render_snapshot(self.expected)
        cases = {
            "missing": (None, "cannot be read"),
            "not json": (b"{", "is not UTF-8 encoded JSON"),
            "array": (b"[]", "is not an opentlv-workspace-release-snapshot"),
            "repeated key": (
                canonical.replace("{", '{"schema": null,', 1),
                "is not valid JSON: it repeats the key 'schema'",
            ),
            "other version": (
                canonical.replace('"schema_version": 1', '"schema_version": 2', 1),
                "is not an opentlv-workspace-release-snapshot snapshot of version 1",
            ),
            "CRLF": (
                canonical.replace("\n", "\r\n"),
                "is not in the canonical form",
            ),
            "compact": (
                json.dumps(self.expected),
                "is not in the canonical form",
            ),
        }
        for name, (data, fragment) in cases.items():
            with self.subTest(name):
                self.path.unlink(missing_ok=True)
                if isinstance(data, str):
                    data = data.encode("utf-8")
                if data is not None:
                    self.path.write_bytes(data)
                problems = self.verify()
                self.assertEqual(len(problems), 1, problems)
                self.assertIn(fragment, problems[0].message)


if __name__ == "__main__":
    unittest.main()
