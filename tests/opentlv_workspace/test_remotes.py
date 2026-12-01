# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

from __future__ import annotations

import unittest

from opentlv_workspace.inventory import Repository
from opentlv_workspace.remotes import DEFAULT_TRANSPORT, Transport, remote_url

REPOSITORY = Repository("github.com", "OpenTLV", "opentlv", "checkout-dir")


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

    def test_transport_values(self) -> None:
        self.assertEqual([item.value for item in Transport], ["https", "ssh"])
        self.assertIs(DEFAULT_TRANSPORT, Transport.HTTPS)
        with self.assertRaises(ValueError):
            Transport("git")


if __name__ == "__main__":
    unittest.main()
