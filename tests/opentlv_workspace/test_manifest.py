# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

from __future__ import annotations

import re
import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path

from opentlv_workspace.inventory import INVENTORY_FILE, Repository, load_inventory
from opentlv_workspace.manifest import (
    MANIFEST_FILE,
    ManifestError,
    ManifestResult,
    Pin,
    load_manifest,
    read_manifest,
    revision_problem,
    validate_manifest,
)
from tests.support import (
    REPOSITORY_ROOT,
    VALID_PINS,
    manifest_text,
    pin,
    write_text,
)

INVENTORY = (
    Repository("github.com", "OpenTLV", ".github", ".github"),
    Repository("github.com", "OpenTLV", "opentlv", "opentlv"),
)
SHA = "0123456789abcdef0123456789abcdef01234567"
GITHUB = "github.com/OpenTLV/.github"
OPENTLV = "github.com/OpenTLV/opentlv"


def messages(result: ManifestResult) -> list[str]:
    return [str(diagnostic) for diagnostic in result.diagnostics]


def problems(
    *entries: object, inventory: Sequence[Repository] | None = INVENTORY
) -> list[str]:
    data = {"version": 1, "repositories": list(entries)}
    return messages(validate_manifest(data, inventory))


def valid_pins() -> list[dict[str, object]]:
    return [dict(item) for item in VALID_PINS]


class RepositoryManifestTest(unittest.TestCase):
    def test_repository_manifest_matches_repository_inventory(self) -> None:
        inventory = load_inventory(REPOSITORY_ROOT / INVENTORY_FILE)
        result = read_manifest(REPOSITORY_ROOT / MANIFEST_FILE, inventory)
        self.assertEqual(messages(result), [])
        self.assertEqual(
            [item.identity for item in result.pins],
            [item.identity for item in inventory],
        )


class ManifestFileTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / MANIFEST_FILE

    def read(
        self, text: str | bytes, inventory: Sequence[Repository] | None = INVENTORY
    ) -> ManifestResult:
        if isinstance(text, bytes):
            self.path.write_bytes(text)
        else:
            write_text(self.path, text)
        return read_manifest(self.path, inventory, source=MANIFEST_FILE)

    def test_valid_manifest_keeps_order(self) -> None:
        result = self.read(manifest_text(VALID_PINS))
        self.assertEqual(messages(result), [])
        self.assertEqual(
            result.pins,
            (
                Pin("github.com", "OpenTLV", ".github", "1" * 40),
                Pin("github.com", "OpenTLV", "opentlv", "2" * 40),
            ),
        )

    def test_valid_manifest_without_inventory(self) -> None:
        result = self.read(manifest_text(VALID_PINS), inventory=None)
        self.assertEqual(messages(result), [])
        self.assertEqual(len(result.pins), 2)

    def test_comments_are_allowed(self) -> None:
        text = "# reviewed pins\n" + manifest_text(VALID_PINS)
        self.assertEqual(messages(self.read(text)), [])

    def test_load_manifest_returns_pins(self) -> None:
        write_text(self.path, manifest_text(VALID_PINS))
        pins = load_manifest(self.path, INVENTORY)
        self.assertEqual([item.revision for item in pins], ["1" * 40, "2" * 40])

    def test_load_manifest_raises_with_diagnostics(self) -> None:
        write_text(self.path, "version = 1\n")
        with self.assertRaises(ManifestError) as context:
            load_manifest(self.path, INVENTORY)
        self.assertEqual(len(context.exception.diagnostics), 1)
        self.assertIn("missing required key 'repositories'", str(context.exception))

    def test_missing_file(self) -> None:
        result = read_manifest(self.path, INVENTORY, source=MANIFEST_FILE)
        self.assertEqual(
            messages(result),
            [
                "integration.toml: file not found; "
                "the manifest must exist at the repository root"
            ],
        )

    def test_source_defaults_to_path(self) -> None:
        result = read_manifest(self.path, INVENTORY)
        self.assertTrue(messages(result)[0].startswith(str(self.path)))

    def test_invalid_toml(self) -> None:
        result = self.read("version = \n")
        self.assertEqual(len(result.diagnostics), 1)
        self.assertIn("integration.toml: invalid TOML:", messages(result)[0])

    def test_invalid_utf8(self) -> None:
        result = self.read(b"version = 1\n# \xff\n")
        self.assertEqual(
            messages(result),
            ["integration.toml: not valid UTF-8 at byte 14; save the file as UTF-8"],
        )


class ManifestStructureTest(unittest.TestCase):
    def test_missing_and_unknown_top_level_keys(self) -> None:
        result = validate_manifest({"workspace": SHA}, INVENTORY)
        self.assertEqual(
            messages(result),
            [
                "integration.toml: missing required key 'version'",
                "integration.toml: missing required key 'repositories'",
                "integration.toml: workspace: unknown key; "
                "allowed keys are version, repositories",
            ],
        )

    def test_top_level_key_order(self) -> None:
        data = {"repositories": valid_pins(), "version": 1}
        self.assertEqual(
            messages(validate_manifest(data, INVENTORY)),
            [
                "integration.toml: keys must be written in the order "
                "version, repositories"
            ],
        )

    def test_version_must_be_an_integer(self) -> None:
        for value, found in (("1", "the string '1'"), (True, "the boolean true")):
            with self.subTest(value=value):
                data = {"version": value, "repositories": valid_pins()}
                self.assertEqual(
                    messages(validate_manifest(data, INVENTORY)),
                    [f"integration.toml: version: must be an integer, found {found}"],
                )

    def test_unsupported_version_stops_validation(self) -> None:
        data = {"version": 2, "repositories": "anything"}
        self.assertEqual(
            messages(validate_manifest(data, INVENTORY)),
            [
                "integration.toml: version: unsupported version 2; "
                "this tool supports version 1"
            ],
        )

    def test_repositories_must_be_an_array_of_tables(self) -> None:
        for value in ({"host": "github.com"}, ["github.com/OpenTLV/opentlv"]):
            with self.subTest(value=value):
                data = {"version": 1, "repositories": value}
                self.assertEqual(
                    messages(validate_manifest(data, INVENTORY)),
                    [
                        "integration.toml: repositories: must be an array of "
                        "tables, written as [[repositories]] sections"
                    ],
                )

    def test_repositories_must_not_be_empty(self) -> None:
        self.assertEqual(
            problems(),
            ["integration.toml: repositories: must contain at least one entry"],
        )

    def test_entry_keys(self) -> None:
        entry = valid_pins()[0]
        del entry["revision"]
        entry["branch"] = "main"
        self.assertEqual(
            problems(entry, valid_pins()[1]),
            [
                "integration.toml: entry 1: missing required key 'revision'",
                "integration.toml: entry 1: branch: unknown key; "
                "allowed keys are host, owner, name, revision",
            ],
        )

    def test_entry_key_order(self) -> None:
        first = valid_pins()[0]
        reordered = {"revision": first["revision"], **first}
        self.assertEqual(
            problems(reordered, valid_pins()[1]),
            [
                "integration.toml: entry 1: keys must be written in the order "
                "host, owner, name, revision"
            ],
        )

    def test_values_must_be_non_empty_strings(self) -> None:
        self.assertEqual(
            problems(pin(name=".github", revision=""), pin(name="opentlv", owner=7)),
            [
                "integration.toml: entry 1: revision: "
                "must be a non-empty string, found an empty string",
                "integration.toml: entry 2: owner: "
                "must be a non-empty string, found int 7",
            ],
        )

    def test_identity_fields_follow_inventory_rules(self) -> None:
        self.assertEqual(
            problems(
                pin(host="https://github.com", name=".github"),
                pin(name="opentlv.git"),
            ),
            [
                "integration.toml: entry 1: host: 'https://github.com' is not a "
                "lowercase DNS host name; write only the host, such as "
                "'github.com', without a scheme, port, user name, or path",
                "integration.toml: entry 2: name: 'opentlv.git' must not end "
                "with '.git'; write the name without the suffix",
            ],
        )


class RevisionTest(unittest.TestCase):
    def test_full_lowercase_sha_is_accepted(self) -> None:
        for value in (SHA, "a" * 40, "db813248c730dd29b217ad90d6a85a562ed98cd6"):
            with self.subTest(value=value):
                self.assertIsNone(revision_problem(value))

    def test_mutable_refs_are_rejected(self) -> None:
        for value in (
            "main",
            "HEAD",
            "refs/heads/main",
            "refs/tags/v1.0.0",
            "origin/main",
            "v1.0.0",
            "HEAD~1",
            f"{SHA}^",
            "main@{1}",
            "release-2026.12",
        ):
            with self.subTest(value=value):
                problem = revision_problem(value)
                self.assertIsNotNone(problem)
                self.assertIn("ref or revision expression, which can move", problem)

    def test_abbreviated_sha_is_rejected(self) -> None:
        self.assertEqual(
            revision_problem(SHA[:7]),
            "is an abbreviated commit SHA of 7 digits; write all 40 hexadecimal digits",
        )
        self.assertIn("39 digits", revision_problem(SHA[:39]) or "")

    def test_too_long_sha_is_rejected(self) -> None:
        for value in (SHA + "8", "a" * 64):
            with self.subTest(value=value):
                problem = revision_problem(value) or ""
                self.assertIn(f"has {len(value)} hexadecimal digits", problem)

    def test_uppercase_sha_is_rejected(self) -> None:
        self.assertEqual(revision_problem(SHA.upper()), "must be written in lowercase")

    def test_null_sha_is_rejected(self) -> None:
        self.assertEqual(
            revision_problem("0" * 40), "is the null object ID, not a commit"
        )

    def test_malformed_values_are_rejected(self) -> None:
        for value in (f" {SHA}", f"{SHA}\n", f"sha1:{SHA}", "main branch", "ünïcode"):
            with self.subTest(value=value):
                self.assertEqual(
                    revision_problem(value),
                    "is not a commit SHA; "
                    "write the full 40-digit lowercase hexadecimal SHA",
                )

    def test_diagnostic_names_entry_and_value(self) -> None:
        pins = valid_pins()
        pins[0]["revision"] = "main"
        self.assertEqual(
            problems(*pins),
            [
                "integration.toml: entry 1: revision: 'main' is a branch, tag, or "
                "other Git ref or revision expression, which can move; pin the "
                "full 40-digit commit SHA that was reviewed"
            ],
        )

    def test_every_revision_problem_is_reported(self) -> None:
        pins = valid_pins()
        pins[0]["revision"] = "main"
        pins[1]["revision"] = SHA[:12]
        found = problems(*pins)
        self.assertEqual(len(found), 2)
        self.assertTrue(re.search(r"entry 1: revision: 'main'", found[0]))
        self.assertTrue(re.search(r"entry 2: revision: '0123456789ab'", found[1]))


class MembershipTest(unittest.TestCase):
    def test_missing_repository(self) -> None:
        self.assertEqual(
            problems(valid_pins()[1]),
            [
                f"integration.toml: repositories: missing a pin for {GITHUB}; "
                "every repository in repositories.toml needs exactly one "
                "reviewed revision"
            ],
        )

    def test_extra_repository(self) -> None:
        self.assertEqual(
            problems(*valid_pins(), pin(name="tools")),
            [
                "integration.toml: entry 3 (github.com/OpenTLV/tools): is not a "
                "managed repository in repositories.toml; pin only repositories "
                "that the inventory lists"
            ],
        )

    def test_repository_on_another_host_or_owner(self) -> None:
        found = problems(
            *valid_pins(),
            pin(host="gitlab.com", name="opentlv"),
            pin(owner="Fork", name="opentlv"),
        )
        self.assertEqual(len(found), 2)
        for item in found:
            self.assertIn("is not a managed repository", item)

    def test_host_repository_is_never_pinned(self) -> None:
        self.assertEqual(
            problems(*valid_pins(), pin(name="opentlv-workspace")),
            [
                "integration.toml: entry 3 (github.com/OpenTLV/opentlv-workspace): "
                "identifies the host repository github.com/OpenTLV/opentlv-workspace; "
                "the workspace revision is recorded when integration runs and is "
                "never pinned"
            ],
        )

    def test_duplicate_repository(self) -> None:
        pins = valid_pins()
        duplicate = dict(pins[1], revision=SHA)
        self.assertEqual(
            problems(*pins, duplicate),
            [
                f"integration.toml: entry 3 ({OPENTLV}): duplicates the pin of "
                "entry 2; pin each repository once, identities are compared "
                "case-insensitively"
            ],
        )

    def test_duplicate_in_another_case(self) -> None:
        pins = valid_pins()
        duplicate = dict(pins[1], owner="opentlv", name="OpenTLV")
        found = problems(*pins, duplicate)
        self.assertEqual(len(found), 1)
        self.assertIn("duplicates the pin of entry 2", found[0])

    def test_identity_must_be_canonical(self) -> None:
        pins = valid_pins()
        pins[1]["owner"] = "opentlv"
        self.assertEqual(
            problems(*pins),
            [
                "integration.toml: entry 2 (github.com/opentlv/opentlv): must be "
                f"written as in repositories.toml: {OPENTLV}"
            ],
        )

    def test_order_follows_inventory(self) -> None:
        self.assertEqual(
            problems(*reversed(valid_pins())),
            [
                f"integration.toml: entry 2 ({GITHUB}): is out of order; list "
                "pins in the order of repositories.toml: "
                f"{GITHUB}, {OPENTLV}"
            ],
        )

    def test_missing_pin_not_reported_for_malformed_entry(self) -> None:
        # The malformed entry may be the pin that looks missing, so only its
        # own problem is reported.
        pins = valid_pins()
        pins[0]["name"] = "bad name"
        found = problems(*pins)
        self.assertEqual(len(found), 1)
        self.assertIn("entry 1: name:", found[0])

    def test_entry_numbers_count_malformed_entries(self) -> None:
        # Diagnostics name entries by their position in the file, also after
        # a malformed entry that validation left out.
        malformed = pin(name=".github", revision="main")
        opentlv = valid_pins()[1]
        self.assertEqual(
            problems(
                malformed,
                opentlv,
                dict(opentlv, revision=SHA),
                pin(name="tools"),
                pin(name="opentlv-workspace"),
            ),
            [
                "integration.toml: entry 1: revision: 'main' is a branch, tag, or "
                "other Git ref or revision expression, which can move; pin the "
                "full 40-digit commit SHA that was reviewed",
                f"integration.toml: entry 3 ({OPENTLV}): duplicates the pin of "
                "entry 2; pin each repository once, identities are compared "
                "case-insensitively",
                "integration.toml: entry 4 (github.com/OpenTLV/tools): is not a "
                "managed repository in repositories.toml; pin only repositories "
                "that the inventory lists",
                "integration.toml: entry 5 (github.com/OpenTLV/opentlv-workspace): "
                "identifies the host repository github.com/OpenTLV/opentlv-workspace; "
                "the workspace revision is recorded when integration runs and is "
                "never pinned",
            ],
        )

    def test_order_names_entry_by_file_position(self) -> None:
        # The order is checked only when every entry is well-formed, so the
        # entry number already matches the file; this pins that behavior.
        pins = valid_pins()
        self.assertEqual(
            problems(pins[1], pins[0]),
            [
                f"integration.toml: entry 2 ({GITHUB}): is out of order; list "
                "pins in the order of repositories.toml: "
                f"{GITHUB}, {OPENTLV}"
            ],
        )

    def test_result_pins_skip_malformed_entries(self) -> None:
        malformed = pin(name=".github", revision="main")
        data = {"version": 1, "repositories": [malformed, valid_pins()[1]]}
        result = validate_manifest(data, INVENTORY)
        self.assertEqual([item.name for item in result.pins], ["opentlv"])

    def test_membership_not_checked_without_inventory(self) -> None:
        self.assertEqual(
            problems(pin(name="tools"), pin(name="other"), inventory=None), []
        )

    def test_same_revision_for_two_repositories_is_allowed(self) -> None:
        pins = valid_pins()
        pins[1]["revision"] = pins[0]["revision"]
        self.assertEqual(problems(*pins), [])


if __name__ == "__main__":
    unittest.main()
