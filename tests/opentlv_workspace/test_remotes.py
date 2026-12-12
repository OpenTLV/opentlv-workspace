# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

from __future__ import annotations

import unittest

from opentlv_workspace.remotes import (
    DEFAULT_TRANSPORT,
    REDACTED_REMOTE,
    RemoteError,
    RemoteIdentity,
    Transport,
    parse_remote,
    redact_remote,
    remote_url,
)
from opentlv_workspace.submodules import Repository

REPOSITORY = Repository("github.com", "OpenTLV", "opentlv", "checkout-dir")
SECRET = "s3cr3t-T0ken"

MALFORMED_REMOTES = (
    "",
    "   ",
    "opentlv",
    "../opentlv",
    "/srv/git/OpenTLV/opentlv.git",
    "C:/repos/OpenTLV/opentlv.git",
    "C:OpenTLV/opentlv",
    "\\\\server\\share\\opentlv.git",
    "file:///srv/git/OpenTLV/opentlv.git",
    "http://github.com/OpenTLV/opentlv.git",
    "git://github.com/OpenTLV/opentlv.git",
    "git+ssh://git@github.com/OpenTLV/opentlv.git",
    "https://github.com:8443/OpenTLV/opentlv.git",
    "https://github.com:/OpenTLV/opentlv.git",
    "ssh://git@github.com:2222/OpenTLV/opentlv.git",
    "https://github.com",
    "https://github.com/",
    "https:///OpenTLV/opentlv.git",
    "https://github.com/OpenTLV",
    "https://github.com/OpenTLV/opentlv/tree/main",
    "https://github.com//OpenTLV/opentlv.git",
    "https://github.com/OpenTLV/opentlv//",
    "https://github.com/OpenTLV/opentlv.git?ref=main",
    "https://github.com/OpenTLV/opentlv.git#main",
    "https://[::1]/OpenTLV/opentlv.git",
    "https://github.com./OpenTLV/opentlv.git",
    "https://git_hub.com/OpenTLV/opentlv.git",
    "https://github.com/-OpenTLV/opentlv.git",
    "https://github.com/Open%54LV/opentlv.git",
    "https://github.com/OpenTLV/open tlv.git",
    "https://github.com/OpenTLV/.git",
    "https://github.com/OpenTLV/...git",
    "git@github.com:/OpenTLV/opentlv.git",
    "git@github.com:OpenTLV",
    "@github.com:OpenTLV/opentlv.git",
    "git user@github.com:OpenTLV/opentlv.git",
    "ssh://@github.com/OpenTLV/opentlv.git",
    "github.com:",
)


class RemoteUrlTest(unittest.TestCase):
    def test_https(self) -> None:
        self.assertEqual(
            remote_url(REPOSITORY, Transport.HTTPS),
            "https://github.com/OpenTLV/opentlv.git",
        )

    def test_ssh(self) -> None:
        self.assertEqual(
            remote_url(REPOSITORY, Transport.SSH),
            "git@github.com:OpenTLV/opentlv.git",
        )

    def test_url_ignores_checkout_directory(self) -> None:
        for transport in Transport:
            self.assertNotIn("checkout-dir", remote_url(REPOSITORY, transport))

    def test_unsupported_transport_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            remote_url(REPOSITORY, "ftp")  # type: ignore[arg-type]

    def test_transport_values(self) -> None:
        self.assertEqual([item.value for item in Transport], ["https", "ssh"])
        self.assertIs(DEFAULT_TRANSPORT, Transport.HTTPS)
        with self.assertRaises(ValueError):
            Transport("git")


class ParseRemoteTest(unittest.TestCase):
    def test_equivalent_forms_match(self) -> None:
        remotes = [
            "https://github.com/OpenTLV/opentlv.git",
            "https://github.com/OpenTLV/opentlv",
            "https://github.com/OpenTLV/opentlv/",
            "https://github.com/OpenTLV/opentlv.git/",
            "https://github.com:443/OpenTLV/opentlv.git",
            "HTTPS://GitHub.com/opentlv/OpenTLV.GIT",
            f"https://{SECRET}@github.com/OpenTLV/opentlv.git",
            f"https://user:{SECRET}@github.com/OpenTLV/opentlv.git",
            "ssh://git@github.com/OpenTLV/opentlv.git",
            "ssh://github.com/OpenTLV/opentlv",
            "ssh://git@github.com:22/OpenTLV/opentlv.git",
            "git@github.com:OpenTLV/opentlv.git",
            "git@github.com:OpenTLV/opentlv",
            "git@GITHUB.COM:OpenTLV/opentlv.git/",
            "github.com:OpenTLV/opentlv.git",
            "  git@github.com:OpenTLV/opentlv.git\n",
        ]
        for remote in remotes:
            with self.subTest(remote=remote):
                self.assertTrue(parse_remote(remote).matches(REPOSITORY))

    def test_derived_urls_round_trip(self) -> None:
        for transport in Transport:
            with self.subTest(transport=transport):
                identity = parse_remote(remote_url(REPOSITORY, transport))
                self.assertEqual(
                    identity, RemoteIdentity("github.com", "OpenTLV", "opentlv")
                )

    def test_identity_is_canonical(self) -> None:
        identity = parse_remote("git@GitHub.com:OpenTLV/Repo.Name_x.GIT")
        self.assertEqual(identity.host, "github.com")
        self.assertEqual(identity.owner, "OpenTLV")
        self.assertEqual(identity.name, "Repo.Name_x")
        self.assertEqual(identity.identity, "github.com/OpenTLV/Repo.Name_x")
        self.assertEqual(identity.identity_key, "github.com/opentlv/repo.name_x")

    def test_only_one_git_suffix_is_removed(self) -> None:
        with self.assertRaises(RemoteError):
            parse_remote("https://github.com/OpenTLV/opentlv.git.git")

    def test_different_identities_do_not_match(self) -> None:
        remotes = [
            "https://github.com/OpenTLV/opentlv-workspace.git",
            "https://github.com/OpenTLV/.github.git",
            "https://github.com/other/opentlv.git",
            "https://gitlab.com/OpenTLV/opentlv.git",
            "git@github.example.com:OpenTLV/opentlv.git",
            "https://github.com/OpenTLV/opentlv.github",
        ]
        for remote in remotes:
            with self.subTest(remote=remote):
                self.assertFalse(parse_remote(remote).matches(REPOSITORY))

    def test_malformed_and_unsupported_remotes_fail(self) -> None:
        for remote in MALFORMED_REMOTES:
            with self.subTest(remote=remote), self.assertRaises(RemoteError):
                parse_remote(remote)

    def test_errors_never_repeat_the_remote(self) -> None:
        remotes = [
            f"ssh://git:{SECRET}@github.com/OpenTLV/opentlv.git",
            f"git:{SECRET}@github.com:OpenTLV/opentlv.git",
            f"https://{SECRET}@github.com:8443/OpenTLV/opentlv.git",
            f"https://{SECRET}@github.com/OpenTLV/opentlv.git?token={SECRET}",
            f"https://user:{SECRET}@github.com/OpenTLV",
            f"http://user:{SECRET}@github.com/OpenTLV/opentlv.git",
            f"https://{SECRET}@/OpenTLV/opentlv.git",
        ]
        for remote in remotes:
            with self.subTest(remote=remote):
                with self.assertRaises(RemoteError) as caught:
                    parse_remote(remote)
                self.assertNotIn(SECRET, str(caught.exception))
                self.assertIsNone(caught.exception.__cause__)


class RedactRemoteTest(unittest.TestCase):
    def test_removes_credentials(self) -> None:
        cases = {
            f"https://{SECRET}@github.com/OpenTLV/opentlv.git": (
                "https://***@github.com/OpenTLV/opentlv.git"
            ),
            f"https://user:{SECRET}@github.com/OpenTLV/opentlv.git": (
                "https://***@github.com/OpenTLV/opentlv.git"
            ),
            f"https://{SECRET}@github.com:443/OpenTLV/opentlv/": (
                "https://***@github.com:443/OpenTLV/opentlv/"
            ),
            f"{SECRET}@github.com:OpenTLV/opentlv.git": (
                "***@github.com:OpenTLV/opentlv.git"
            ),
            f"ssh://{SECRET}@github.com/OpenTLV/opentlv.git": (
                "ssh://***@github.com/OpenTLV/opentlv.git"
            ),
        }
        for remote, expected in cases.items():
            with self.subTest(remote=remote):
                self.assertEqual(redact_remote(remote), expected)

    def test_rejected_remotes_are_redacted_whole(self) -> None:
        for remote in MALFORMED_REMOTES:
            with self.subTest(remote=remote):
                self.assertEqual(redact_remote(remote), REDACTED_REMOTE)

    def test_invalid_remotes_with_credentials_are_redacted_whole(self) -> None:
        for remote in (
            SECRET,
            f"https://user:{SECRET}",
            f"ssh://user:{SECRET}",
            f"https://{SECRET}",
            f"https://github.com:{SECRET}/OpenTLV/opentlv.git",
            f"https://user:{SECRET}@github.com:{SECRET}/OpenTLV/opentlv.git",
            f"https://github.com/OpenTLV/opentlv/{SECRET}",
            f"https://github.com/OpenTLV/opentlv.git?token={SECRET}",
            f"https://github.com/OpenTLV/opentlv.git#{SECRET}",
            f"git@github.com:OpenTLV/opentlv.git?token={SECRET}",
            f"ssh://git:{SECRET}@github.com/OpenTLV/opentlv.git",
            f"ssh://{SECRET}!@github.com/OpenTLV/opentlv.git",
            f"git+x{SECRET}@github.com:OpenTLV/opentlv.git",
            f"invalid://{SECRET}@host/repo",
            f"http://user:{SECRET}@github.com/OpenTLV/opentlv.git",
            f"file:///srv/git/{SECRET}/opentlv.git",
            f"git://{SECRET}@github.com/OpenTLV/opentlv.git",
            f"git:{SECRET}@github.com:OpenTLV/opentlv.git",
            f"user:{SECRET}@github.com:OpenTLV/opentlv.git",
            f"https:/user:{SECRET}@github.com/OpenTLV/opentlv.git",
            f"github.com/OpenTLV/opentlv?access_token={SECRET}",
            f"/srv/git/opentlv.git?token={SECRET}",
            f"C:/repos/opentlv.git?token={SECRET}",
            f"C:{SECRET}@host/repo",
            f"\\\\server\\share\\{SECRET}",
            f"https://github.com/OpenTLV/opentlv.git\n{SECRET}",
            f"https://github.com/OpenTLV/opentlv.git {SECRET}",
            f"https://github.com/OpenTLV/{SECRET}\x1b[0m",
            f"{SECRET} git@github.com:OpenTLV/opentlv.git",
        ):
            with self.subTest(remote=remote):
                self.assertEqual(redact_remote(remote), REDACTED_REMOTE)

    def test_never_reveals_credentials(self) -> None:
        # The secret is in the position of user information, a password, or
        # a port in every case.
        remotes = [
            f"{prefix}{SECRET}{suffix}"
            for prefix in (
                "",
                "https://",
                "https://u:",
                "https://github.com:",
                "ssh://git:",
                "ssh://u:",
                "git:",
                "x://",
            )
            for suffix in (
                "",
                "@",
                "@github.com/o/n",
                "@github.com:o/n",
                "@h:o/n?q",
            )
        ]
        for remote in remotes:
            with self.subTest(remote=remote):
                self.assertNotIn(SECRET, redact_remote(remote))

    def test_keeps_remotes_without_credentials(self) -> None:
        for remote in (
            "https://github.com/OpenTLV/opentlv.git",
            "HTTPS://GitHub.com:443/OpenTLV/opentlv/",
            "ssh://git@github.com/OpenTLV/opentlv.git",
            "ssh://github.com:22/OpenTLV/opentlv.git",
            "git@github.com:OpenTLV/opentlv.git",
            "github.com:OpenTLV/opentlv.git",
        ):
            with self.subTest(remote=remote):
                self.assertEqual(redact_remote(remote), remote)

    def test_only_the_lowercase_ssh_user_git_is_kept(self) -> None:
        cases = {
            "SSH://git@github.com/OpenTLV/opentlv.git": (
                "SSH://git@github.com/OpenTLV/opentlv.git"
            ),
            "https://git@github.com/OpenTLV/opentlv.git": (
                "https://***@github.com/OpenTLV/opentlv.git"
            ),
            "ssh://Git@github.com/OpenTLV/opentlv.git": (
                "ssh://***@github.com/OpenTLV/opentlv.git"
            ),
            "Git@github.com:OpenTLV/opentlv.git": "***@github.com:OpenTLV/opentlv.git",
        }
        for remote, expected in cases.items():
            with self.subTest(remote=remote):
                self.assertEqual(redact_remote(remote), expected)

    def test_ignores_surrounding_white_space(self) -> None:
        self.assertEqual(
            redact_remote("  git@github.com:OpenTLV/opentlv.git\n"),
            "git@github.com:OpenTLV/opentlv.git",
        )


if __name__ == "__main__":
    unittest.main()
