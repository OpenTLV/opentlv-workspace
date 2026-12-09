# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Run scripts/release_gate.py as the release-gate job does."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from opentlv_workspace.release_gate import PLATFORMS, SMOKE_SCENARIOS
from tests.opentlv_workspace.test_release_gate import (
    RUN_ID,
    artifacts_record,
    jobs_record,
    mutate,
    run_record,
    write_artifact,
    write_json,
)
from tests.opentlv_workspace.test_snapshot import OTHER
from tests.support import (
    REPOSITORY_ROOT,
    SYSTEM_GIT,
    commit_all,
    isolate_git,
    make_host,
    run_git,
    snapshot,
    write_text,
)

SCRIPT = REPOSITORY_ROOT / "scripts" / "release_gate.py"
SNAPSHOT_SCRIPT = REPOSITORY_ROOT / "scripts" / "release_snapshot.py"


def run(script: Path, *args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    """Run a script; -B keeps Python from writing bytecode caches."""
    return subprocess.run(
        [sys.executable, "-B", str(script), *args],
        cwd=cwd,
        capture_output=True,
        encoding="utf-8",
        check=False,
    )


@unittest.skipIf(SYSTEM_GIT is None, "Git is not installed")
class ReleaseGateScriptTest(unittest.TestCase):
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
        write_json(self.api / "run.json", run_record(self.revision))
        write_json(self.api / "jobs.json", jobs_record(self.revision))
        write_json(self.api / "artifacts.json", artifacts_record(self.revision))
        self.output = self.host / "build" / "release"

    def gate(
        self, *args: str, revision: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        return run(
            SCRIPT,
            "--revision",
            revision or self.revision,
            "--run-id",
            str(RUN_ID),
            "--run",
            str(self.api / "run.json"),
            "--jobs",
            str(self.api / "jobs.json"),
            "--artifacts",
            str(self.api / "artifacts.json"),
            "--evidence",
            str(self.evidence),
            "--root",
            str(self.host),
            *args,
            cwd=self.base,
        )

    def test_passing_candidate_gets_snapshots_that_verify(self) -> None:
        tracked = {
            key: value
            for key, value in snapshot(self.host).items()
            if not key.startswith("build")
        }
        result = self.gate()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertIn(f"Candidate revision: {self.revision}", result.stdout)
        self.assertIn(f"Release workflow run: {RUN_ID}", result.stdout)
        self.assertIn("The candidate passed the release gate.", result.stdout)
        self.assertEqual(
            sorted(path.name for path in self.output.iterdir()),
            ["snapshot-remote.json", "snapshot-sibling.json"],
        )
        for scenario in SMOKE_SCENARIOS:
            path = self.output / f"snapshot-{scenario}.json"
            self.assertIn(f"with the {scenario} smoke: {path}", result.stdout)
            evidence: list[str] = []
            for platform in PLATFORMS:
                evidence.extend(
                    [
                        "--evidence",
                        str(
                            self.evidence
                            / f"full-integration-{scenario}-{platform.image}"
                            / "full-integration.json"
                        ),
                    ]
                )
            verified = run(
                SNAPSHOT_SCRIPT,
                "verify",
                str(path),
                "--root",
                str(self.host),
                "--revision",
                self.revision,
                *evidence,
                cwd=self.base,
            )
            self.assertEqual(verified.returncode, 0, verified.stderr)
        after = snapshot(self.host)
        self.assertEqual(
            {k: v for k, v in after.items() if not k.startswith("build")}, tracked
        )

    def test_failed_gate_writes_nothing(self) -> None:
        mutate(
            self.api / "jobs.json",
            lambda r: r["jobs"][4].update(conclusion="failure"),
        )
        result = self.gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "job 'full-remote / full-integration': conclusion is \"failure\"",
            result.stderr,
        )
        self.assertIn(
            "The candidate did not pass the release gate: 1 problem(s) found.",
            result.stderr,
        )
        self.assertFalse(self.output.exists())

    def test_other_candidate_fails(self) -> None:
        result = self.gate(revision=OTHER)
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"not at the candidate revision {OTHER}", result.stderr)
        self.assertFalse(self.output.exists())

    def test_unwritable_snapshot_fails(self) -> None:
        blocker = self.base / "blocker"
        blocker.write_text("", encoding="utf-8")
        result = self.gate("--output", str(blocker / "release"))
        self.assertEqual(result.returncode, 1)
        self.assertIn("the snapshot cannot be written", result.stderr)

    def test_usage_errors_exit_with_2(self) -> None:
        for args in (
            ("--revision", "abc"),
            ("--run-id", "0"),
            ("--run-id", "x"),
            ("--root", str(self.base / "missing")),
        ):
            with self.subTest(args=args):
                result = self.gate(*args)
                self.assertEqual(result.returncode, 2, result.stderr)
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
