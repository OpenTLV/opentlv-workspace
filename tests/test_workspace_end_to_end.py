# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Reproduce the hosted Full integration workflow with every managed repository.

A fixture remote serves each repository that the real .gitmodules lists, and
a host commit pins them as the workspace does, so the layout check, the
submodule initialization, Full integration, and the release snapshot run in
the order of docs/integration.md for exactly the managed repositories.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from opentlv_workspace.submodules import read_submodules
from tests.support import (
    REPOSITORY_ROOT,
    SYSTEM_GIT,
    full_report_violations,
    isolate_git,
    make_pinned_workspace,
    run_git,
)

SCRIPTS = REPOSITORY_ROOT / "scripts"


def run(script: str, *args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    """Run a workspace script with the Git isolation of the calling test.

    -B keeps Python from writing bytecode caches next to the scripts.
    """
    return subprocess.run(
        [sys.executable, "-B", str(SCRIPTS / script), *args],
        cwd=cwd,
        env=dict(os.environ),
        capture_output=True,
        encoding="utf-8",
        check=False,
    )


@unittest.skipIf(SYSTEM_GIT is None, "Git is not installed")
class WorkspaceEndToEndTest(unittest.TestCase):
    def setUp(self) -> None:
        assert SYSTEM_GIT is not None
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        isolate_git(self, self.base, remotes=self.base / "remotes")
        managed = read_submodules(REPOSITORY_ROOT, SYSTEM_GIT)
        self.assertTrue(managed.valid, managed.diagnostics)
        entries = [
            {
                "host": item.host,
                "owner": item.owner,
                "name": item.name,
                "directory": item.directory,
            }
            for item in managed.repositories
        ]
        self.workspace = make_pinned_workspace(self.base, entries=entries)
        self.host = self.workspace.host
        self.revision = run_git("rev-parse", "HEAD", cwd=self.host).strip()

    def test_fresh_host_passes_full_integration_and_gets_a_snapshot(self) -> None:
        layout = run(
            "check_layout.py",
            "--root",
            str(self.host),
            "--revision",
            self.revision,
            cwd=self.base,
        )
        self.assertEqual(layout.returncode, 0, layout.stderr)

        paths = self.workspace.init_submodules()
        for item in self.workspace.entries:
            self.assertEqual(
                run_git("rev-parse", "HEAD", cwd=paths[item["name"]]).strip(),
                self.workspace.revisions[item["name"]],
            )
        # Initialized submodules leave the host clean, as ignore = all says.
        self.assertEqual(run_git("status", "--porcelain", cwd=self.host), "")

        output = self.base / "full"
        full = run(
            "run_full_integration.py",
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
        self.assertEqual(report["workspace"], {"revision": self.revision})
        self.assertEqual(
            [item["directory"] for item in report["repositories"]],
            [item["directory"] for item in self.workspace.entries],
        )
        for item in report["repositories"]:
            self.assertEqual(item["verified_in"], ["existing", "remote"])
            self.assertEqual(item["coverage"], "checkout-only")

        snapshot = self.base / "snapshot.json"
        generated = run(
            "release_snapshot.py",
            "generate",
            "--root",
            str(self.host),
            "--evidence",
            str(output / "full-integration.json"),
            "--output",
            str(snapshot),
            cwd=self.base,
        )
        self.assertEqual(generated.returncode, 0, generated.stderr)
        data = json.loads(snapshot.read_text(encoding="utf-8"))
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

    def test_uninitialized_submodules_fail_only_the_existing_scenario(self) -> None:
        output = self.base / "full"
        full = run(
            "run_full_integration.py",
            "--root",
            str(self.host),
            "--transport",
            "ssh",
            "--output",
            str(output),
            cwd=self.base,
        )
        self.assertEqual(full.returncode, 1)
        for item in self.workspace.entries:
            self.assertIn(
                f"git submodule update --init -- repos/{item['directory']}",
                full.stderr,
            )
        existing = json.loads((output / "existing.json").read_text(encoding="utf-8"))
        remote = json.loads((output / "remote.json").read_text(encoding="utf-8"))
        self.assertEqual(existing["status"], "failed")
        self.assertEqual(remote["status"], "passed")
        # The existing scenario never initializes a submodule.
        for item in self.workspace.entries:
            self.assertEqual(os.listdir(self.workspace.repos / item["directory"]), [])


if __name__ == "__main__":
    unittest.main()
