# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Gate fixture release candidates on fixture Full integration evidence."""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any

from opentlv_workspace.provenance import render_report
from opentlv_workspace.release_gate import (
    ARTIFACT_PREFIX,
    PLATFORMS,
    REPOSITORY,
    SMOKE_SCENARIOS,
    WORKFLOW_PATH,
    GateResult,
    Oracles,
    Platform,
    artifact_name,
    artifact_problems,
    caller_job,
    check_release_gate,
    job_problems,
    required_artifacts,
    required_jobs,
    run_problems,
    snapshot_name,
)
from opentlv_workspace.selection import Scenario
from opentlv_workspace.snapshot import generate_snapshot
from tests.opentlv_workspace.test_full_integration import (
    PINS,
    make_report,
    make_smoke_report,
)
from tests.opentlv_workspace.test_snapshot import OTHER, full_evidence
from tests.support import (
    REPOSITORY_ROOT,
    SYSTEM_GIT,
    VALID_PINS,
    commit_all,
    full_report_violations,
    isolate_git,
    make_host,
    manifest_text,
    report_violations,
    run_git,
    smoke_report_violations,
    snapshot,
    write_text,
)

RUN_ID = 48500000001
CANDIDATE = "d" * 40
ORACLES = Oracles(
    provenance=report_violations,
    smoke=smoke_report_violations,
    full=full_report_violations,
)


def run_record(revision: str = CANDIDATE) -> dict[str, Any]:
    """Return the GitHub API object of a release run, as GitHub writes it."""
    repository = {"id": 1, "full_name": REPOSITORY}
    return {
        "id": RUN_ID,
        "name": "Release",
        "path": WORKFLOW_PATH,
        "event": "workflow_dispatch",
        "head_branch": "main",
        "head_sha": revision,
        "run_attempt": 1,
        "status": "in_progress",
        "conclusion": None,
        "repository": repository,
        "head_repository": dict(repository),
    }


def jobs_record(revision: str = CANDIDATE) -> dict[str, Any]:
    """Return the GitHub API list of the latest jobs of a passing release run.

    It also lists the gate itself, which is still in progress.
    """
    jobs = [
        {
            "id": 1000 + index,
            "run_id": RUN_ID,
            "run_attempt": 1,
            "name": name,
            "workflow_name": "Release",
            "head_sha": revision,
            "head_branch": "main",
            "status": "completed",
            "conclusion": "success",
        }
        for index, name in enumerate(required_jobs())
    ]
    jobs.append(
        {
            **jobs[0],
            "id": 2000,
            "name": "release-gate",
            "status": "in_progress",
            "conclusion": None,
        }
    )
    return {"total_count": len(jobs), "jobs": jobs}


def artifacts_record(revision: str = CANDIDATE) -> dict[str, Any]:
    """Return the GitHub API list of the artifacts of a passing release run."""
    artifacts = [
        {
            "id": 3000 + index,
            "name": name,
            "size_in_bytes": 4096,
            "expired": False,
            "digest": "sha256:" + f"{index:x}" * 64,
            "workflow_run": {
                "id": RUN_ID,
                "repository_id": 1,
                "head_repository_id": 1,
                "head_branch": "main",
                "head_sha": revision,
            },
        }
        for index, name in enumerate(required_artifacts())
    ]
    return {"total_count": len(artifacts), "artifacts": artifacts}


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(render_report(value).encode("utf-8"))  # type: ignore[arg-type]


def write_artifact(
    directory: Path, scenario: Scenario, platform: Platform, revision: str
) -> Path:
    """Write the reports that one platform of one Full integration run uploads.

    The reports are written out from the documented formats, as full
    integration writes them on ``platform`` with the smoke in ``scenario``.
    """
    base = directory / artifact_name(scenario, platform)
    smoke = scenario.value if platform.smoke else None
    write_json(
        base / "full-integration.json",
        full_evidence(
            revision, smoke=smoke, system=platform.system, machine=platform.machine
        ),
    )
    for checked in ("sibling", "remote"):
        write_json(
            base / f"{checked}.json", make_report(checked, workspace_revision=revision)
        )
    if smoke is not None:
        report = make_smoke_report(smoke, workspace_revision=revision)
        report["toolchain"].update(system=platform.system, machine=platform.machine)
        write_json(base / "core-smoke" / "report.json", report)
    return base


def mutate(path: Path, change: Callable[[dict[str, Any]], object]) -> None:
    """Rewrite the JSON file at ``path`` after applying ``change`` to it."""
    value = json.loads(path.read_text(encoding="utf-8"))
    change(value)
    write_json(path, value)


class RunProblemsTest(unittest.TestCase):
    def test_release_run_of_the_candidate_is_accepted(self) -> None:
        self.assertEqual(run_problems(run_record(), RUN_ID, CANDIDATE), [])

    def test_other_runs_are_rejected(self) -> None:
        cases: dict[str, tuple[str, Callable[[dict[str, Any]], object]]] = {
            "other run": (
                f"id is 7, not {RUN_ID}",
                lambda r: r.update(id=7),
            ),
            "run ID as text": (
                f'id is "{RUN_ID}", not {RUN_ID}',
                lambda r: r.update(id=str(RUN_ID)),
            ),
            "other workflow": (
                'path is ".github/workflows/full-integration.yml", not '
                f'"{WORKFLOW_PATH}"',
                lambda r: r.update(path=".github/workflows/full-integration.yml"),
            ),
            "other event": (
                'event is "push", not "workflow_dispatch"',
                lambda r: r.update(event="push"),
            ),
            "other branch": (
                'head_branch is "release", not "main"',
                lambda r: r.update(head_branch="release"),
            ),
            "other commit": (
                f'head_sha is "{OTHER}", not "{CANDIDATE}"',
                lambda r: r.update(head_sha=OTHER),
            ),
            "other repository": (
                f'repository.full_name is "fork/opentlv-workspace", not "{REPOSITORY}"',
                lambda r: r["repository"].update(full_name="fork/opentlv-workspace"),
            ),
            "other head repository": (
                f'head_repository.full_name is null, not "{REPOSITORY}"',
                lambda r: r.pop("head_repository"),
            ),
        }
        for name, (problem, change) in cases.items():
            with self.subTest(name):
                run = run_record()
                change(run)
                self.assertEqual(run_problems(run, RUN_ID, CANDIDATE), [problem])


class JobProblemsTest(unittest.TestCase):
    def test_passed_jobs_are_accepted(self) -> None:
        self.assertEqual(job_problems(jobs_record(), RUN_ID, CANDIDATE), [])

    def test_names_cover_both_runs_on_every_platform(self) -> None:
        self.assertEqual(
            required_jobs(),
            (
                "candidate",
                "full-remote / full integration (ubuntu-24.04)",
                "full-remote / full integration (windows-2022)",
                "full-remote / full integration (macos-15)",
                "full-remote / full-integration",
                "full-sibling / full integration (ubuntu-24.04)",
                "full-sibling / full integration (windows-2022)",
                "full-sibling / full integration (macos-15)",
                "full-sibling / full-integration",
            ),
        )

    def test_jobs_that_did_not_pass_at_the_candidate_are_rejected(self) -> None:
        macos = "full-sibling / full integration (macos-15)"
        aggregate = "full-remote / full-integration"

        def job(name: str) -> Callable[[dict[str, Any]], dict[str, Any]]:
            return lambda r: next(j for j in r["jobs"] if j["name"] == name)

        cases: dict[str, tuple[str, Callable[[dict[str, Any]], object]]] = {
            "failed": (
                f'job {macos!r}: conclusion is "failure", not "success"',
                lambda r: job(macos)(r).update(conclusion="failure"),
            ),
            "cancelled": (
                f'job {macos!r}: conclusion is "cancelled", not "success"',
                lambda r: job(macos)(r).update(conclusion="cancelled"),
            ),
            "skipped": (
                f'job {aggregate!r}: conclusion is "skipped", not "success"',
                lambda r: job(aggregate)(r).update(conclusion="skipped"),
            ),
            "still running": (
                f'job {aggregate!r}: status is "in_progress", not "completed"',
                lambda r: job(aggregate)(r).update(status="in_progress"),
            ),
            "other commit": (
                f'job {macos!r}: head_sha is "{OTHER}", not "{CANDIDATE}"',
                lambda r: job(macos)(r).update(head_sha=OTHER),
            ),
            "other run": (
                f"job {macos!r}: run_id is 9, not {RUN_ID}",
                lambda r: job(macos)(r).update(run_id=9),
            ),
            "missing": (
                f"has no job {macos!r}",
                lambda r: r.update(
                    jobs=[j for j in r["jobs"] if j["name"] != macos],
                    total_count=len(r["jobs"]) - 1,
                ),
            ),
            "repeated": (
                f"has 2 jobs named {macos!r}; it is ambiguous which one counts",
                lambda r: r.update(
                    jobs=[*r["jobs"], dict(job(macos)(r))],
                    total_count=len(r["jobs"]) + 1,
                ),
            ),
        }
        for name, (problem, change) in cases.items():
            with self.subTest(name):
                listing = jobs_record()
                change(listing)
                self.assertEqual(job_problems(listing, RUN_ID, CANDIDATE), [problem])

    def test_incomplete_or_malformed_listing_is_rejected(self) -> None:
        listing = jobs_record()
        listing["total_count"] += 100
        self.assertIn(
            "an incomplete list cannot show that nothing is missing",
            job_problems(listing, RUN_ID, CANDIDATE)[0],
        )
        self.assertEqual(
            job_problems({"jobs": "none"}, RUN_ID, CANDIDATE),
            ["is not a GitHub list of workflow jobs"],
        )


class ArtifactProblemsTest(unittest.TestCase):
    def test_artifacts_of_the_run_are_accepted(self) -> None:
        self.assertEqual(artifact_problems(artifacts_record(), RUN_ID, CANDIDATE), [])

    def test_names_cover_both_runs_on_every_platform(self) -> None:
        self.assertEqual(
            required_artifacts(),
            tuple(
                f"full-integration-{scenario}-{image}"
                for scenario in ("remote", "sibling")
                for image in ("ubuntu-24.04", "windows-2022", "macos-15")
            ),
        )

    def test_other_artifacts_are_rejected(self) -> None:
        name = "full-integration-remote-windows-2022"

        def artifact(r: dict[str, Any]) -> dict[str, Any]:
            return next(a for a in r["artifacts"] if a["name"] == name)

        def add(r: dict[str, Any], item: dict[str, Any]) -> None:
            r["artifacts"].append(item)
            r["total_count"] += 1

        cases: dict[str, tuple[str, Callable[[dict[str, Any]], object]]] = {
            "missing": (
                f"has no artifact {name!r}",
                lambda r: r.update(
                    artifacts=[a for a in r["artifacts"] if a["name"] != name],
                    total_count=r["total_count"] - 1,
                ),
            ),
            "expired": (
                f"artifact {name!r}: expired is true, not false",
                lambda r: artifact(r).update(expired=True),
            ),
            "other run": (
                f"artifact {name!r}: workflow_run.id is 5, not {RUN_ID}",
                lambda r: artifact(r)["workflow_run"].update(id=5),
            ),
            "other commit": (
                f'artifact {name!r}: workflow_run.head_sha is "{OTHER}", not '
                f'"{CANDIDATE}"',
                lambda r: artifact(r)["workflow_run"].update(head_sha=OTHER),
            ),
            "repeated": (
                f"has 2 artifacts named {name!r}; it is ambiguous which one counts",
                lambda r: add(r, {**artifact(r), "id": 9}),
            ),
            "manual run name": (
                "has the artifact 'full-integration-ubuntu-24.04', which no Full "
                "integration run of the release workflow uploads",
                lambda r: add(
                    r, {**artifact(r), "name": "full-integration-ubuntu-24.04"}
                ),
            ),
        }
        for case, (problem, change) in cases.items():
            with self.subTest(case):
                listing = artifacts_record()
                change(listing)
                self.assertEqual(
                    artifact_problems(listing, RUN_ID, CANDIDATE), [problem]
                )

    def test_unrelated_artifacts_are_not_judged(self) -> None:
        listing = artifacts_record()
        listing["artifacts"].append({**listing["artifacts"][0], "name": "other"})
        listing["total_count"] += 1
        self.assertEqual(artifact_problems(listing, RUN_ID, CANDIDATE), [])


class WorkflowConsistencyTest(unittest.TestCase):
    """The gate expects exactly the jobs and artifacts that the workflows have."""

    def read(self, name: str) -> str:
        return (REPOSITORY_ROOT / ".github" / "workflows" / name).read_text(
            encoding="utf-8"
        )

    def test_platforms_are_the_full_integration_matrix(self) -> None:
        text = self.read("full-integration.yml")
        matrix = re.findall(r"- os: (\S+)\n\s+smoke: (true|false)\n", text)
        self.assertEqual(
            matrix,
            [(item.image, "true" if item.smoke else "false") for item in PLATFORMS],
        )
        self.assertIn("name: full integration (${{ matrix.os }})", text)
        self.assertIn("\n  full-integration:\n    name: full-integration\n", text)
        artifact = "${{ inputs.core-smoke }}-${{ matrix.os }}"
        self.assertIn(f"name: {ARTIFACT_PREFIX}{artifact}\n", text)

    def test_release_workflow_runs_both_smoke_scenarios(self) -> None:
        text = self.read("release.yml")
        self.assertTrue((REPOSITORY_ROOT / WORKFLOW_PATH).is_file())
        self.assertIn("\n  candidate:\n    name: candidate\n", text)
        for scenario in SMOKE_SCENARIOS:
            self.assertRegex(
                text,
                rf"\n  {caller_job(scenario)}:\n    needs: candidate\n"
                r"    uses: \./\.github/workflows/full-integration\.yml.*\n"
                rf"    with:\n      core-smoke: {scenario.value}\n",
            )

    def test_release_notes_use_the_same_pin_before_ci_and_publication(self) -> None:
        candidate, publish = self.read("release.yml").split("\n  publish:\n")
        notes_step = (
            r"release_notes\.py \\\n"
            r'\s+--changelog CHANGELOG\.md --version "\$VERSION"'
        )
        tools_pin = r"repository: OpenTLV/\.github\n\s+ref: ([0-9a-f]{40})\n"
        pins = []
        for job in (candidate.split("\n  full-remote:\n")[0], publish):
            self.assertRegex(job, notes_step)
            matches = re.findall(tools_pin, job)
            self.assertEqual(len(matches), 1)
            pins.extend(matches)
        self.assertEqual(pins[0], pins[1])

    def test_publisher_requires_the_gate_and_uses_the_captured_sha(self) -> None:
        validation, publish = self.read("release.yml").split("\n  publish:\n")
        self.assertIn("needs: [candidate, release-gate, attest]", publish)
        self.assertIn("needs.release-gate.result == 'success'", publish)
        self.assertIn("needs.attest.result == 'success'", publish)
        self.assertIn("environment: release", publish)
        self.assertNotIn("secrets.", validation)
        self.assertIn('test "$CANDIDATE_SHA" = "$GITHUB_SHA"', publish)
        self.assertIn('test "$(git rev-parse HEAD)" = "$CANDIDATE_SHA"', publish)
        self.assertIn("CANDIDATE_SHA: ${{ needs.candidate.outputs.sha }}", publish)
        self.assertIn('--sha "$CANDIDATE_SHA"', publish)

    def test_attestation_uses_the_gate_artifact_and_both_snapshots(self) -> None:
        validation, rest = self.read("release.yml").split("\n  attest:\n")
        attest, publish = rest.split("\n  publish:\n")
        self.assertIn(
            "snapshot-artifact-id: ${{ steps.snapshots.outputs.artifact-id }}",
            validation,
        )
        self.assertIn("needs: release-gate", attest)
        self.assertIn('[[ "$SNAPSHOT_ARTIFACT_ID" =~ ^[1-9][0-9]*$ ]]', attest)
        self.assertIn(
            "artifact-ids: ${{ needs.release-gate.outputs.snapshot-artifact-id }}",
            attest,
        )
        self.assertIn("digest-mismatch: error", attest)
        for scenario in SMOKE_SCENARIOS:
            self.assertIn(f"/release-snapshots/{snapshot_name(scenario)}\n", attest)
        for permission in ("id-token: write", "attestations: write"):
            self.assertIn(permission, attest)
            self.assertNotIn(permission, validation + publish)


@unittest.skipIf(SYSTEM_GIT is None, "Git is not installed")
class CheckReleaseGateTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        isolate_git(self, self.base)
        self.host = make_host(self.base / "candidate")
        write_text(self.host / ".gitignore", "build/\n")
        run_git("init", "--quiet", "--initial-branch=main", cwd=self.host)
        self.revision = commit_all(self.host, "Add the candidate")
        self.evidence = self.base / "evidence"
        for scenario in SMOKE_SCENARIOS:
            for platform in PLATFORMS:
                write_artifact(self.evidence, scenario, platform, self.revision)
        self.api = self.base / "api"
        self.run_file = self.api / "run.json"
        self.jobs_file = self.api / "jobs.json"
        self.artifacts_file = self.api / "artifacts.json"
        write_json(self.run_file, run_record(self.revision))
        write_json(self.jobs_file, jobs_record(self.revision))
        write_json(self.artifacts_file, artifacts_record(self.revision))
        self.output = self.host / "build" / "release"

    def check(self, *, revision: str | None = None) -> GateResult:
        return check_release_gate(
            self.host,
            self.evidence,
            run=self.run_file,
            jobs=self.jobs_file,
            artifacts=self.artifacts_file,
            revision=revision or self.revision,
            run_id=RUN_ID,
            output=self.output,
            oracles=ORACLES,
        )

    def artifact(self, scenario: str, image: str) -> Path:
        return self.evidence / f"full-integration-{scenario}-{image}"

    def assert_rejected(self, result: GateResult, *fragments: str) -> None:
        self.assertEqual(result.snapshots, ())
        messages = [str(item) for item in result.diagnostics]
        for fragment in fragments:
            self.assertTrue(
                any(fragment in item for item in messages), (fragment, messages)
            )

    def test_candidate_with_complete_evidence_passes(self) -> None:
        before = snapshot(self.host)
        evidence = snapshot(self.evidence)
        result = self.check()
        self.assertEqual(result.diagnostics, ())
        self.assertEqual(result.pins, PINS)
        self.assertEqual([item[0] for item in result.snapshots], list(SMOKE_SCENARIOS))
        for scenario, found in result.snapshots:
            expected = generate_snapshot(
                self.host,
                [
                    self.artifact(scenario.value, item.image) / "full-integration.json"
                    for item in PLATFORMS
                ],
                revision=self.revision,
            ).snapshot
            self.assertEqual(found, expected)
            self.assertEqual(
                [entry["options"]["core_smoke"] for entry in found["evidence"]],
                [None, scenario.value, scenario.value],
            )
            self.assertEqual(
                [entry["platform"]["system"] for entry in found["evidence"]],
                ["Darwin", "Linux", "Windows"],
            )
        self.assertEqual(snapshot(self.host), before)
        self.assertEqual(snapshot(self.evidence), evidence)

    def test_run_records_are_checked(self) -> None:
        mutate(self.run_file, lambda r: r.update(path=".github/workflows/x.yml"))
        mutate(
            self.jobs_file,
            lambda r: r["jobs"][1].update(conclusion="cancelled"),
        )
        mutate(self.artifacts_file, lambda r: r["artifacts"][0].update(expired=True))
        self.assert_rejected(
            self.check(),
            f"run: {self.run_file}: path is",
            f"jobs: {self.jobs_file}: job 'full-remote / full integration "
            '(ubuntu-24.04)\': conclusion is "cancelled"',
            f"artifacts: {self.artifacts_file}: artifact "
            "'full-integration-remote-ubuntu-24.04': expired is true",
        )

    def test_unreadable_run_records_are_rejected(self) -> None:
        self.run_file.unlink()
        self.jobs_file.write_text('{"a": 1, "a": 2}', encoding="utf-8")
        self.artifacts_file.write_text("[]", encoding="utf-8")
        self.assert_rejected(
            self.check(),
            f"run: {self.run_file}: cannot be read",
            "repeats the key 'a'",
            f"artifacts: {self.artifacts_file}: is not a JSON object",
        )

    def test_candidate_at_another_revision_is_rejected(self) -> None:
        result = self.check(revision=OTHER)
        self.assert_rejected(
            result,
            f"not at the candidate revision {OTHER}",
            f'head_sha is "{self.revision}", not "{OTHER}"',
            f'records the workspace revision "{self.revision}", not the '
            f"candidate {OTHER}",
        )

    def test_evidence_of_another_revision_is_rejected(self) -> None:
        base = self.artifact("sibling", "windows-2022")
        for name in ("full-integration.json", "remote.json", "core-smoke/report.json"):
            mutate(base / name, lambda r: r["workspace"].update(revision=OTHER))
        self.assert_rejected(
            self.check(),
            f'{base / "remote.json"}: records the workspace revision "{OTHER}"',
            f"{base / 'core-smoke' / 'report.json'}: records the workspace revision",
            f'{base / "full-integration.json"}: workspace.revision is "{OTHER}"',
        )

    def test_stale_pins_are_rejected(self) -> None:
        pins = [VALID_PINS[0], {**VALID_PINS[1], "revision": "e" * 40}]
        write_text(self.host / "integration.toml", manifest_text(pins))
        self.revision = commit_all(self.host, "Change the Core pin")
        mutate(self.run_file, lambda r: r.update(head_sha=self.revision))
        mutate(
            self.jobs_file,
            lambda r: [job.update(head_sha=self.revision) for job in r["jobs"]],
        )
        mutate(
            self.artifacts_file,
            lambda r: [
                item["workflow_run"].update(head_sha=self.revision)
                for item in r["artifacts"]
            ],
        )
        for scenario in SMOKE_SCENARIOS:
            for platform in PLATFORMS:
                base = self.artifact(scenario.value, platform.image)
                for path in base.rglob("*.json"):
                    mutate(
                        path, lambda r: r["workspace"].update(revision=self.revision)
                    )
        self.assert_rejected(
            self.check(),
            "expects another repository or revision than integration.toml for opentlv",
            "expects another Core repository or revision than integration.toml",
            f'repositories[1].revision is "{"2" * 40}", not "{"e" * 40}"',
        )

    def test_missing_and_unexpected_artifacts_are_rejected(self) -> None:
        missing = self.artifact("remote", "macos-15")
        shutil.rmtree(missing)
        extra = self.evidence / "full-integration-ubuntu-24.04"
        extra.mkdir()
        self.assert_rejected(
            self.check(),
            f"evidence: {missing}: was not downloaded",
            f"evidence: {extra}: is not the download of a required artifact",
            f"{missing / 'full-integration.json'}: cannot be read",
        )

    def test_missing_and_malformed_reports_are_rejected(self) -> None:
        linux = self.artifact("remote", "ubuntu-24.04")
        windows = self.artifact("sibling", "windows-2022")
        (linux / "sibling.json").unlink()
        (linux / "core-smoke" / "report.json").write_text("{", encoding="utf-8")
        mutate(windows / "remote.json", lambda r: r.update(extra=1))
        mutate(windows / "core-smoke" / "report.json", lambda r: r.pop("steps"))
        self.assert_rejected(
            self.check(),
            f"{linux / 'sibling.json'}: cannot be read",
            f"{linux / 'core-smoke' / 'report.json'}: is not UTF-8 encoded JSON",
            f"{windows / 'remote.json'}: does not follow the documented format",
            f"{windows / 'core-smoke' / 'report.json'}: does not follow the "
            "documented format",
        )

    def test_failed_scenario_and_smoke_reports_are_rejected(self) -> None:
        linux = self.artifact("sibling", "ubuntu-24.04")
        write_json(
            linux / "remote.json",
            make_report("remote", status="failed", workspace_revision=self.revision),
        )
        write_json(
            linux / "core-smoke" / "report.json",
            make_smoke_report(
                "sibling", status="failed", workspace_revision=self.revision
            ),
        )
        self.assert_rejected(
            self.check(),
            f"{linux / 'remote.json'}: says failed, but the check exited with status 0",
            f"{linux / 'core-smoke' / 'report.json'}: says failed, but the smoke "
            "exited with status 0",
        )

    def test_reports_of_another_platform_or_smoke_are_rejected(self) -> None:
        # The Linux reports of the run stand in for those of Windows.
        windows = self.artifact("remote", "windows-2022")
        shutil.rmtree(windows)
        shutil.copytree(self.artifact("remote", "ubuntu-24.04"), windows)
        # The sibling run uploads reports of a remote smoke.
        sibling = self.artifact("sibling", "ubuntu-24.04")
        for name in ("full-integration.json", "core-smoke/report.json"):
            shutil.copyfile(
                self.artifact("remote", "ubuntu-24.04") / name, sibling / name
            )
        self.assert_rejected(
            self.check(),
            f"{windows / 'full-integration.json'}: records the platform Linux "
            "x86_64, not Windows AMD64 of windows-2022",
            f"{windows / 'core-smoke' / 'report.json'}: ran on Linux x86_64, not "
            "on Windows AMD64 of windows-2022",
            f"{sibling / 'full-integration.json'}: records the Core smoke scenario "
            '"remote", not "sibling"',
            f"{sibling / 'core-smoke' / 'report.json'}: records the 'remote' "
            "scenario, not 'sibling'",
        )

    def test_smoke_evidence_on_macos_is_rejected(self) -> None:
        macos = self.artifact("remote", "macos-15")
        shutil.copytree(
            self.artifact("remote", "ubuntu-24.04") / "core-smoke",
            macos / "core-smoke",
        )
        self.assert_rejected(
            self.check(),
            f"{macos / 'core-smoke'}: holds Core smoke evidence, but the smoke "
            "does not run on macos-15",
        )

    def test_snapshot_output_that_would_change_the_checkout_is_rejected(
        self,
    ) -> None:
        self.output = self.host
        self.assert_rejected(
            self.check(),
            "is in the candidate checkout at a path that Git does not ignore",
        )


if __name__ == "__main__":
    unittest.main()
