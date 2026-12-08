# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Run scripts/checkout_pinned_siblings.py as a maintainer or CI job would."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.support import (
    REPOSITORY_ROOT,
    SYSTEM_GIT,
    VALID_ENTRIES,
    commit_all,
    full_report_violations,
    isolate_git,
    make_checkout,
    make_pinned_workspace,
    manifest_text,
    run_git,
    snapshot,
    write_text,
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
        self.workspace = make_pinned_workspace(self.base)
        self.host = self.workspace.host
        self.parent = self.workspace.parent

    def checkout(self, *args: str) -> subprocess.CompletedProcess[str]:
        return run(SCRIPT, "--root", str(self.host), *args, cwd=self.base)

    def test_prepared_siblings_pass_full_integration(self) -> None:
        result = self.checkout("--transport", "ssh")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertIn(f"Sibling checkouts: {self.parent}", result.stdout)
        self.assertEqual(result.stdout.count("status: checked out and verified"), 2)
        self.assertIn(
            "Checked out 2 pinned repositories next to the host checkout.",
            result.stdout,
        )
        for item in VALID_ENTRIES:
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
            [item["verified_in"] for item in report["repositories"]],
            [["sibling", "remote"], ["sibling", "remote"]],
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

    def test_failed_checkout_exits_one_and_is_kept(self) -> None:
        pins = [
            {
                **{key: item[key] for key in ("host", "owner", "name")},
                "revision": (
                    "3" * 40
                    if item["name"] == "opentlv"
                    else self.workspace.revisions[item["name"]]
                ),
            }
            for item in VALID_ENTRIES
        ]
        write_text(self.host / "integration.toml", manifest_text(pins))
        commit_all(self.host, "Pin an unknown commit")
        result = self.checkout("--transport", "ssh")
        self.assertEqual(result.returncode, 1)
        self.assertIn("git fetch failed", result.stderr)
        self.assertIn("1 of 2 repositories could not be checked out", result.stderr)
        self.assertTrue((self.parent / "opentlv").is_dir())
        self.assertTrue((self.parent / ".github").is_dir())

    def test_default_https_transport_is_refused_offline(self) -> None:
        # The isolated Git refuses HTTPS, so the default transport fails
        # before it contacts a server.
        result = self.checkout()
        self.assertEqual(result.returncode, 1)
        self.assertIn("2 of 2 repositories could not be checked out", result.stderr)

    def test_invalid_manifest_exits_one_and_creates_nothing(self) -> None:
        pins = [
            {
                **{key: item[key] for key in ("host", "owner", "name")},
                "revision": "main",
            }
            for item in VALID_ENTRIES
        ]
        write_text(self.host / "integration.toml", manifest_text(pins))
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
