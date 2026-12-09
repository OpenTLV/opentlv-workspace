# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Run scripts/release_snapshot.py as a maintainer or release job would."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from opentlv_workspace.provenance import render_report
from tests.opentlv_workspace.test_snapshot import OTHER, full_evidence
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

SCRIPT = REPOSITORY_ROOT / "scripts" / "release_snapshot.py"


def run(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    """Run the script; -B keeps Python from writing bytecode caches."""
    return subprocess.run(
        [sys.executable, "-B", str(SCRIPT), *args],
        cwd=cwd,
        capture_output=True,
        encoding="utf-8",
        check=False,
    )


@unittest.skipIf(SYSTEM_GIT is None, "Git is not installed")
class ReleaseSnapshotScriptTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        isolate_git(self, self.base)
        self.host = make_host(self.base / "candidate")
        write_text(self.host / ".gitignore", "build/\n")
        run_git("init", "--quiet", "--initial-branch=main", cwd=self.host)
        self.revision = commit_all(self.host, "Add the candidate")
        self.evidence = self.base / "evidence" / "full-integration.json"
        self.evidence.parent.mkdir()
        self.evidence.write_bytes(
            render_report(full_evidence(self.revision)).encode("utf-8")
        )
        self.default = self.host / "build" / "release" / "snapshot.json"

    def generate(self, *args: str) -> subprocess.CompletedProcess[str]:
        return run(
            "generate",
            "--root",
            str(self.host),
            "--evidence",
            str(self.evidence),
            *args,
            cwd=self.base,
        )

    def verify(self, path: Path, *args: str) -> subprocess.CompletedProcess[str]:
        return run(
            "verify",
            str(path),
            "--root",
            str(self.host),
            "--evidence",
            str(self.evidence),
            *args,
            cwd=self.base,
        )

    def test_generate_writes_a_snapshot_that_verifies(self) -> None:
        tracked = {
            key: value
            for key, value in snapshot(self.host).items()
            if not key.startswith("build")
        }
        result = self.generate("--revision", self.revision)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertIn(f"Candidate revision: {self.revision}", result.stdout)
        self.assertIn(
            "opentlv (github.com/OpenTLV/opentlv): " + "2" * 40, result.stdout
        )
        self.assertIn(f"Snapshot: {self.default}", result.stdout)
        data = self.default.read_bytes()
        self.assertNotIn(b"\r\n", data)
        self.assertEqual(json.loads(data)["workspace"]["revision"], self.revision)
        # Only the ignored build directory changed.
        after = snapshot(self.host)
        self.assertEqual(
            {k: v for k, v in after.items() if not k.startswith("build")}, tracked
        )

        again = self.generate()
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(self.default.read_bytes(), data)

        verified = self.verify(self.default, "--revision", self.revision)
        self.assertEqual(verified.returncode, 0, verified.stderr)
        self.assertIn("The snapshot is verified.", verified.stdout)

    def test_failed_generate_writes_nothing(self) -> None:
        output = self.base / "out" / "snapshot.json"
        result = self.generate("--output", str(output), "--revision", OTHER)
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"not at the candidate revision {OTHER}", result.stderr)
        self.assertIn("No snapshot was written: 1 problem(s) found.", result.stderr)
        self.assertFalse(output.parent.exists())

    def test_output_in_the_checkout_that_git_does_not_ignore_fails(self) -> None:
        before = snapshot(self.host)
        for name in ("integration.toml", "README.md"):
            with self.subTest(name):
                result = run(
                    "generate",
                    "--evidence",
                    str(self.evidence),
                    "--output",
                    name,
                    "--root",
                    str(self.host),
                    cwd=self.host,
                )
                self.assertEqual(result.returncode, 1)
                self.assertIn(
                    f"error: output: {self.host / name}: is in the candidate "
                    "checkout at a path that Git does not ignore",
                    result.stderr,
                )
                self.assertIn("No snapshot was written", result.stderr)
                self.assertEqual(snapshot(self.host), before)

    def test_unwritable_snapshot_fails(self) -> None:
        output = self.base / "out"
        output.mkdir()
        result = self.generate("--output", str(output))
        self.assertEqual(result.returncode, 1)
        self.assertIn("the snapshot cannot be written", result.stderr)

    def test_tampered_snapshot_fails_verification(self) -> None:
        self.assertEqual(self.generate().returncode, 0)
        text = self.default.read_text("utf-8").replace("2" * 40, OTHER)
        write_text(self.default, text)
        result = self.verify(self.default)
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            f'error: {self.default}: repositories[1].revision is "{OTHER}"',
            result.stderr,
        )
        self.assertIn(
            "The snapshot is not verified: 1 problem(s) found.", result.stderr
        )

    def test_usage_errors_exit_with_2(self) -> None:
        cases = {
            "no command": (),
            "no evidence": ("generate", "--root", str(self.host)),
            "branch revision": (
                "generate",
                "--evidence",
                str(self.evidence),
                "--revision",
                "main",
            ),
            "abbreviated revision": (
                "verify",
                "snapshot.json",
                "--evidence",
                str(self.evidence),
                "--revision",
                self.revision[:7],
            ),
            "missing root": (
                "generate",
                "--evidence",
                str(self.evidence),
                "--root",
                str(self.base / "missing"),
            ),
        }
        for name, args in cases.items():
            with self.subTest(name):
                result = run(*args, cwd=self.base)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertFalse(self.default.exists())


if __name__ == "__main__":
    unittest.main()
