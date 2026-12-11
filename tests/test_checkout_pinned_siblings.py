# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Run scripts/checkout_pinned_siblings.py as a maintainer or CI job would."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

from tests.support import (
    REPOSITORY_ROOT,
    SYSTEM_GIT,
    full_report_violations,
    isolate_git,
    make_checkout,
    make_pinned_workspace,
    run_git,
    snapshot,
)

SCRIPT = REPOSITORY_ROOT / "scripts" / "checkout_pinned_siblings.py"
FULL_SCRIPT = REPOSITORY_ROOT / "scripts" / "run_full_integration.py"


def run(script: Path, *args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    """Run ``script`` with the Git isolation of the calling test.

    -B keeps Python from writing bytecode caches next to the scripts.
    """
    return subprocess.run(
        [sys.executable, "-B", str(script), *args],
        cwd=cwd,
        env=dict(os.environ),
        capture_output=True,
        encoding="utf-8",
        check=False,
    )


@unittest.skipIf(SYSTEM_GIT is None, "Git is not installed")
class CheckoutPinnedSiblingsScriptTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        isolate_git(self, self.base, remotes=self.base / "remotes")
        with (REPOSITORY_ROOT / "repositories.toml").open("rb") as inventory:
            entries = tomllib.load(inventory)["repositories"]
        self.workspace = make_pinned_workspace(self.base, entries=entries)
        self.host = self.workspace.host
        self.parent = self.workspace.parent

    def checkout(self, *args: str) -> subprocess.CompletedProcess[str]:
        return run(SCRIPT, "--root", str(self.host), *args, cwd=self.base)

    def test_prepared_siblings_pass_full_integration(self) -> None:
        result = self.checkout("--transport", "ssh")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertIn(f"Sibling checkouts: {self.parent}", result.stdout)
        count = len(self.workspace.entries)
        self.assertEqual(result.stdout.count("status: checked out and verified"), count)
        self.assertIn(
            f"Checked out {count} pinned repositories next to the host checkout.",
            result.stdout,
        )
        for item in self.workspace.entries:
            path = self.parent / item["directory"]
            self.assertEqual(
                run_git("rev-parse", "HEAD", cwd=path).strip(),
                self.workspace.revisions[item["name"]],
            )
        # The local reproduction of the hosted workflow: full integration of
        # a fresh host checkout passes with the prepared siblings.
        output = self.base / "full"
        full = run(
            FULL_SCRIPT,
            "--root",
            str(self.host),
            "--transport",
            "ssh",
            "--output",
            str(output),
            cwd=self.base,
        )
        self.assertEqual(full.returncode, 0, full.stderr)
        report = json.loads(
            (output / "full-integration.json").read_text(encoding="utf-8")
        )
        self.assertEqual(full_report_violations(report), [])
        self.assertEqual(report["status"], "passed")
        self.assertEqual(
            [item["directory"] for item in report["repositories"]],
            [item["directory"] for item in self.workspace.entries],
        )
        for item in report["repositories"]:
            self.assertEqual(item["verified_in"], ["sibling", "remote"])
            self.assertEqual(item["coverage"], "checkout-only")

        release = self.base / "snapshot.json"
        evidence = output / "full-integration.json"
        generated = run(
            REPOSITORY_ROOT / "scripts" / "release_snapshot.py",
            "generate",
            "--root",
            str(self.host),
            "--evidence",
            str(evidence),
            "--output",
            str(release),
            cwd=self.base,
        )
        self.assertEqual(generated.returncode, 0, generated.stderr)
        data = json.loads(release.read_text(encoding="utf-8"))
        self.assertEqual(
            data["repositories"],
            [
                {
                    "directory": entry["directory"],
                    "repository": f"{entry['host']}/{entry['owner']}/{entry['name']}",
                    "revision": self.workspace.revisions[entry["name"]],
                }
                for entry in self.workspace.entries
            ],
        )
        self.assertEqual(
            data["evidence"][0]["coverage"],
            {entry["directory"]: "checkout-only" for entry in self.workspace.entries},
        )

    def test_existing_sibling_exits_one_and_changes_nothing(self) -> None:
        existing = make_checkout(self.parent / "opentlv")
        before = snapshot(self.parent)
        result = self.checkout("--transport", "ssh")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(snapshot(self.parent), before)
        self.assertIn(
            f"error: github.com/OpenTLV/opentlv: {existing}: already exists and "
            "was not changed",
            result.stderr,
        )
        self.assertIn("nothing was checked out and nothing was changed", result.stderr)
        self.assertFalse((self.parent / ".github").exists())

    def test_default_https_transport_is_refused_offline(self) -> None:
        # The isolated Git refuses HTTPS, so the default transport fails
        # before it contacts a server. test_pinned_siblings.py covers a
        # failure that does not stop the next repository.
        result = self.checkout()
        self.assertEqual(result.returncode, 1)
        self.assertIn("git fetch failed", result.stderr)
        count = len(self.workspace.entries)
        self.assertIn(
            f"{count} of {count} repositories could not be checked out", result.stderr
        )
        self.assertIn("was kept for inspection", result.stderr)
        for item in self.workspace.entries:
            self.assertTrue((self.parent / item["directory"] / ".git").is_dir())

    def test_invalid_manifest_exits_one_and_creates_nothing(self) -> None:
        self.workspace.pin({".github": "main", "opentlv": "main"})
        result = self.checkout("--transport", "ssh")
        self.assertEqual(result.returncode, 1)
        self.assertIn("error: integration.toml:", result.stderr)
        self.assertIn("nothing was checked out", result.stderr)
        self.assertEqual(sorted(os.listdir(self.parent)), ["opentlv-workspace"])

    def test_usage_error_exits_two(self) -> None:
        result = self.checkout("--transport", "ftp")
        self.assertEqual(result.returncode, 2)
        missing = run(SCRIPT, "--root", str(self.base / "missing"), cwd=self.base)
        self.assertEqual(missing.returncode, 2)
        self.assertIn("is not a directory", missing.stderr)
        self.assertEqual(sorted(os.listdir(self.parent)), ["opentlv-workspace"])


if __name__ == "__main__":
    unittest.main()
