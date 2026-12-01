# SPDX-FileCopyrightText: 2026 Marek Cingel
# SPDX-License-Identifier: MIT

"""Derive remote URLs for managed repositories and reduce remotes to identities.

The inventory records transport-independent identities. The remote URL for
each transport, and how a remote URL reduces to an identity, are defined in
the "Repository identity" section of docs/inventory.md.

Remote URLs can carry credentials, so :class:`RemoteError` messages never
repeat any part of the remote. Use :func:`redact_remote` to show a remote
in a diagnostic.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

from opentlv_workspace.inventory import (
    Repository,
    host_problem,
    name_problem,
    owner_problem,
)


class Transport(StrEnum):
    """A Git transport that bootstrap can use to reach a managed repository."""

    HTTPS = "https"
    SSH = "ssh"


DEFAULT_TRANSPORT = Transport.HTTPS

DEFAULT_PORTS = {Transport.HTTPS: 443, Transport.SSH: 22}
REDACTED_REMOTE = "<redacted remote>"
SUPPORTED_FORMS = (
    "https://<host>/<owner>/<name>.git, ssh://git@<host>/<owner>/<name>.git, "
    "or git@<host>:<owner>/<name>.git"
)

_URL = re.compile(
    r"(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*)://"
    r"(?P<authority>[^/?#]*)(?P<path>[^?#]*)(?P<rest>[?#].*)?",
    re.DOTALL,
)
# Git reads "[user@]host:path" as SCP-style SSH when the first colon comes
# before any slash.
_SCP = re.compile(r"(?:(?P<user>[^@/:]*)@)?(?P<host>[^@/:]*):(?P<path>.*)", re.DOTALL)
_SSH_USER = re.compile(r"[A-Za-z0-9._-]+")
_SSH_DEFAULT_USER = "git"
_PORT = re.compile(r"[0-9]+")
_DRIVE_LETTER = re.compile(r"[A-Za-z]")
_GIT_SUFFIX = ".git"


class RemoteError(ValueError):
    """Raised by :func:`parse_remote` for a malformed or unsupported remote."""


@dataclass(frozen=True)
class RemoteIdentity:
    """The repository identity that a remote URL refers to.

    ``host`` is lowercase. ``owner`` and ``name`` keep the case of the
    remote, and ``name`` has no ``.git`` suffix.
    """

    host: str
    owner: str
    name: str

    @property
    def identity(self) -> str:
        """The identity, such as ``github.com/OpenTLV/opentlv``."""
        return f"{self.host}/{self.owner}/{self.name}"

    @property
    def identity_key(self) -> str:
        """The identity in the case-insensitive form used for comparison."""
        return self.identity.lower()

    def matches(self, repository: Repository) -> bool:
        """Return whether this remote identifies ``repository``."""
        return self.identity_key == repository.identity_key


def remote_url(repository: Repository, transport: Transport) -> str:
    """Return the remote URL of ``repository`` for ``transport``."""
    path = f"{repository.owner}/{repository.name}.git"
    if transport is Transport.HTTPS:
        return f"https://{repository.host}/{path}"
    if transport is Transport.SSH:
        return f"git@{repository.host}:{path}"
    raise ValueError(f"unsupported transport {transport!r}")


def parse_remote(remote: str) -> RemoteIdentity:
    """Reduce a remote URL to its identity, or raise :class:`RemoteError`.

    Supported forms are HTTPS and SSH URLs and SCP-style SSH, each with or
    without the ``.git`` suffix and a trailing slash. Surrounding white
    space, such as the newline that ``git remote get-url`` prints, is
    ignored. The user name, any credentials, and the default port of the
    transport do not change the identity.
    """
    text = remote.strip()
    if not text:
        raise RemoteError("the remote is empty")
    url = _URL.fullmatch(text)
    if url is not None:
        return _parse_url(url)
    if "://" not in text:
        scp = _SCP.fullmatch(text)
        if scp is not None and not _DRIVE_LETTER.fullmatch(scp["host"]):
            return _parse_scp(scp)
    raise RemoteError(f"the remote is not a supported form; use {SUPPORTED_FORMS}")


def redact_remote(remote: str) -> str:
    """Return ``remote`` in a form that is safe to show in a diagnostic.

    A remote is shown only if :func:`parse_remote` accepts it, so its host,
    port, and path have passed validation and it has no query or fragment.
    User information is then replaced with ``***``, because a token can be
    written as the user name; only the conventional SSH user ``git`` is
    kept. Any other remote is replaced by :data:`REDACTED_REMOTE` as a
    whole, so a remote that fails validation never reveals credentials. The
    :class:`RemoteError` from :func:`parse_remote` explains why it failed.
    """
    try:
        parse_remote(remote)
    except RemoteError:
        return REDACTED_REMOTE
    text = remote.strip()
    url = _URL.fullmatch(text)
    if url is not None:
        userinfo, at, host_port = url["authority"].rpartition("@")
        if not at:
            return text
        if url["scheme"].lower() == Transport.SSH and userinfo == _SSH_DEFAULT_USER:
            return text
        return f"{url['scheme']}://***@{host_port}{url['path']}"
    scp = _SCP.fullmatch(text)
    if scp is None:  # parse_remote accepts only the forms above.
        return REDACTED_REMOTE
    user = scp["user"]
    if user is None or user == _SSH_DEFAULT_USER:
        return text
    return f"***@{scp['host']}:{scp['path']}"


def _parse_url(url: re.Match[str]) -> RemoteIdentity:
    scheme = url["scheme"].lower()
    if scheme not in (Transport.HTTPS, Transport.SSH):
        raise RemoteError(
            f"the remote uses an unsupported scheme; use {SUPPORTED_FORMS}"
        )
    transport = Transport(scheme)
    if url["rest"]:
        raise RemoteError("the remote must not contain a query or fragment")
    userinfo, at, host_port = url["authority"].rpartition("@")
    if at and transport is Transport.SSH:
        _check_ssh_user(userinfo)
    host, colon, port = host_port.partition(":")
    if colon:
        if not _PORT.fullmatch(port):
            raise RemoteError("the remote has an invalid port")
        if int(port) != DEFAULT_PORTS[transport]:
            raise RemoteError(
                f"the remote uses a port other than {DEFAULT_PORTS[transport]}, "
                f"the default {transport.value} port, which the inventory "
                "cannot identify"
            )
    return _identity(host, url["path"].removeprefix("/"))


def _parse_scp(scp: re.Match[str]) -> RemoteIdentity:
    if scp["user"] is not None:
        _check_ssh_user(scp["user"])
    path = scp["path"]
    if path.startswith("/"):
        raise RemoteError(
            "the SCP-style remote has an absolute path; "
            "write it as <user>@<host>:<owner>/<name>.git"
        )
    return _identity(scp["host"], path)


def _check_ssh_user(user: str) -> None:
    if ":" in user:
        raise RemoteError("the SSH remote must not contain a password")
    if not _SSH_USER.fullmatch(user):
        raise RemoteError(
            "the SSH user name may contain only ASCII letters, digits, "
            "'.', '_', and '-'"
        )


def _identity(host: str, path: str) -> RemoteIdentity:
    host = host.lower()
    if not host or host_problem(host) is not None:
        raise RemoteError(
            "the remote host is not a DNS host name; the inventory requires "
            "a host such as 'github.com'"
        )
    segments = path.removesuffix("/").split("/")
    if len(segments) != 2:
        raise RemoteError(
            "the remote path must be exactly <owner>/<name>, "
            "optionally followed by '.git'"
        )
    owner, name = segments
    if name[-len(_GIT_SUFFIX) :].lower() == _GIT_SUFFIX:
        name = name[: -len(_GIT_SUFFIX)]
    if not owner or owner_problem(owner) is not None:
        raise RemoteError(f"the remote owner {_OWNER_RULE}")
    if not name or name_problem(name) is not None:
        raise RemoteError(f"the remote repository name {_NAME_RULE}")
    return RemoteIdentity(host, owner, name)


_OWNER_RULE = (
    "may contain only ASCII letters, digits, and hyphens, "
    "and must not start or end with a hyphen"
)
_NAME_RULE = (
    "may contain only ASCII letters, digits, '.', '_', and '-', "
    "must not be '.' or '..', and may end with one '.git' suffix only"
)
