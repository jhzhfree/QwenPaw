# -*- coding: utf-8 -*-
"""Authenticate Hub users against Active Directory over LDAPS."""

from __future__ import annotations

import os
import ssl
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

from ldap3 import BASE, NONE, SUBTREE, Connection, Server, Tls
from ldap3.core.exceptions import LDAPException
from ldap3.utils.conv import escape_filter_chars
from ldap3.utils.dn import parse_dn

_READER_UPN = "QWENPAW_HUB_AD_READER_UPN"
_READER_PASSWORD_FILE = "QWENPAW_HUB_AD_READER_PASSWORD_FILE"


class DirectoryUnavailable(RuntimeError):
    """The directory could not safely complete authentication."""


@dataclass(frozen=True)
class DirectoryIdentity:
    """Identity and Hub administrator membership verified by the directory."""

    object_guid: UUID
    upn: str
    is_admin: bool


@dataclass(frozen=True)
class _DirectorySettings:
    host: str
    port: int
    base_dn: str
    ca_file: str | None
    admin_group_dn: str


@dataclass(frozen=True)
class _DirectoryUser:
    dn: str
    object_guid: UUID
    upn: str


def _directory_settings() -> _DirectorySettings:
    try:
        url = urlsplit(os.environ.get("QWENPAW_HUB_AD_URL", "").strip())
        base_dn = os.environ.get("QWENPAW_HUB_AD_BASE_DN", "").strip()
        admin_group_dn = os.environ.get(
            "QWENPAW_HUB_AD_ADMIN_GROUP_DN",
            "",
        ).strip()
        host, port = url.hostname, url.port
        if (
            url.scheme != "ldaps"
            or not host
            or any(char.isspace() for char in host)
            or port == 0
            or url.username is not None
            or url.password is not None
            or url.path not in ("", "/")
            or url.query
            or url.fragment
        ):
            raise ValueError("Invalid LDAPS URL.")
        parse_dn(base_dn, strip=True)
        if admin_group_dn:
            parse_dn(admin_group_dn, strip=True)
    except (LDAPException, ValueError) as exc:
        raise DirectoryUnavailable(
            "Active Directory is not configured.",
        ) from exc
    return _DirectorySettings(
        host=host,
        port=port if port is not None else 636,
        base_dn=base_dn,
        ca_file=os.environ.get("QWENPAW_HUB_AD_CA_FILE") or None,
        admin_group_dn=admin_group_dn,
    )


def _reader_credentials() -> tuple[str, str]:
    upn = os.environ.get(_READER_UPN, "").strip()
    path = os.environ.get(_READER_PASSWORD_FILE, "").strip()
    if not _is_upn(upn) or not path:
        raise DirectoryUnavailable("AD session reader is not configured.")
    try:
        password = Path(path).read_text(encoding="utf-8").rstrip("\r\n")
    except (OSError, ValueError) as exc:
        raise DirectoryUnavailable(
            "AD session reader secret is unavailable.",
        ) from exc
    if not password:
        raise DirectoryUnavailable("AD session reader secret is empty.")
    return upn, password


@contextmanager
def _connection(
    settings: _DirectorySettings,
    username: str,
    password: str,
) -> Iterator[Connection]:
    try:
        tls = Tls(
            validate=ssl.CERT_REQUIRED,
            sni=settings.host,
            ca_certs_file=settings.ca_file,
        )
        server = Server(
            settings.host,
            port=settings.port,
            use_ssl=True,
            tls=tls,
            connect_timeout=5,
            get_info=NONE,
        )
        conn = Connection(
            server,
            user=username,
            password=password,
            receive_timeout=5,
            auto_referrals=False,
        )
        try:
            yield conn
        finally:
            with suppress(LDAPException, OSError):
                conn.unbind()
    except (LDAPException, OSError, ValueError, TypeError) as exc:
        raise DirectoryUnavailable("Active Directory is unavailable.") from exc


class ActiveDirectory:
    """Use AD as the authority for Hub sign-in and administrator roles."""

    @staticmethod
    def is_enabled() -> bool:
        """Select AD even when its configuration is incomplete."""
        return any(
            os.environ.get(name, "").strip()
            for name in (
                "QWENPAW_HUB_AD_URL",
                "QWENPAW_HUB_AD_BASE_DN",
                "QWENPAW_HUB_AD_ADMIN_GROUP_DN",
                _READER_UPN,
                _READER_PASSWORD_FILE,
            )
        )

    @staticmethod
    def session_checks_enabled() -> bool:
        """An incomplete reader configuration must also enforce checks."""
        return bool(
            os.environ.get(_READER_UPN, "").strip()
            or os.environ.get(_READER_PASSWORD_FILE, "").strip(),
        )

    @staticmethod
    def probe_session_reader() -> None:
        """Verify the configured reader can bind and see the search base."""
        settings = _directory_settings()
        upn, password = _reader_credentials()
        with _connection(settings, upn, password) as conn:
            if not conn.bind():
                raise DirectoryUnavailable("AD session reader bind failed.")
            found = conn.search(
                settings.base_dn,
                "(objectClass=*)",
                search_scope=BASE,
                attributes=["1.1"],
                size_limit=1,
                time_limit=5,
            )
            if not found or not conn.entries:
                raise DirectoryUnavailable("AD session reader check failed.")

    @staticmethod
    def validate_public_configuration() -> None:
        """Require an explicit AD administrator group on public Hub binds."""
        try:
            settings = _directory_settings()
        except DirectoryUnavailable as exc:
            raise ValueError(
                "Public Hub binding requires a valid LDAPS URL and AD base DN.",
            ) from exc
        if not settings.admin_group_dn:
            raise ValueError(
                "Public Hub binding in AD mode requires "
                "QWENPAW_HUB_AD_ADMIN_GROUP_DN.",
            )
        if ActiveDirectory.session_checks_enabled():
            try:
                _reader_credentials()
            except DirectoryUnavailable as exc:
                raise ValueError(str(exc)) from exc

    def authenticate(
        self,
        upn: str,
        password: str,
    ) -> DirectoryIdentity | None:
        """Validate one enabled directory user and read its identity."""
        reader_upn = os.environ.get(_READER_UPN, "").strip()
        if (
            not password
            or not _is_upn(upn)
            or upn.casefold() == reader_upn.casefold()
        ):
            return None
        settings = _directory_settings()
        with _connection(settings, upn, password) as conn:
            if not conn.bind():
                if (conn.result or {}).get("result") == 49:
                    return None
                raise DirectoryUnavailable("Active Directory bind failed.")
            entry = self._find_user(
                conn,
                settings,
                f"(userPrincipalName={escape_filter_chars(upn)})",
            )
            if entry is None or entry.upn.casefold() != upn.casefold():
                return None

            # Verify credentials against the exact object used for the Hub identity.
            if not conn.rebind(user=entry.dn, password=password):
                if (conn.result or {}).get("result") == 49:
                    return None
                raise DirectoryUnavailable(
                    "Active Directory identity bind failed.",
                )
            return self._identity(conn, settings, entry)

    def lookup_identity(self, object_guid: UUID) -> DirectoryIdentity | None:
        """Read current access by immutable GUID using the session reader."""
        settings = _directory_settings()
        upn, password = _reader_credentials()
        filter_guid = "".join(f"\\{byte:02x}" for byte in object_guid.bytes_le)
        with _connection(settings, upn, password) as conn:
            if not conn.bind():
                raise DirectoryUnavailable("AD session reader bind failed.")
            entry = self._find_user(
                conn,
                settings,
                f"(objectGUID={filter_guid})",
            )
            if entry is None or entry.upn.casefold() == upn.casefold():
                return None
            if entry.object_guid != object_guid:
                raise DirectoryUnavailable(
                    "AD session identity does not match.",
                )
            return self._identity(conn, settings, entry)

    @staticmethod
    def _find_user(
        conn: Connection,
        settings: _DirectorySettings,
        assertion: str,
    ) -> _DirectoryUser | None:
        if not conn.search(
            settings.base_dn,
            f"(&(objectClass=user)(objectCategory=person){assertion})",
            search_scope=SUBTREE,
            attributes=[
                "objectGUID",
                "userPrincipalName",
                "userAccountControl",
                "accountExpires",
            ],
            size_limit=2,
            time_limit=5,
        ):
            if (conn.result or {}).get("result") in (0, 4):
                return None
            raise DirectoryUnavailable("Active Directory lookup failed.")
        if len(conn.entries) != 1:
            return None
        entry = conn.entries[0]
        attributes = entry.entry_raw_attributes
        guids = attributes.get("objectGUID", [])
        names = attributes.get("userPrincipalName", [])
        controls = attributes.get("userAccountControl", [])
        if not (len(guids) == len(controls) == 1):
            raise DirectoryUnavailable(
                "Required AD identity attributes are unreadable.",
            )
        if len(names) != 1 or int(controls[0]) & 2:
            return None
        canonical_upn = names[0].decode("utf-8")
        if not _is_upn(canonical_upn):
            return None
        expires = attributes.get("accountExpires", [])
        if expires:
            expiration = int(expires[0])
            now = (int(time.time()) + 11_644_473_600) * 10_000_000
            if expiration != 0 and expiration <= now:
                return None
        return _DirectoryUser(
            entry.entry_dn,
            UUID(bytes_le=guids[0]),
            canonical_upn,
        )

    @staticmethod
    def _identity(
        conn: Connection,
        settings: _DirectorySettings,
        entry: _DirectoryUser,
    ) -> DirectoryIdentity:
        is_admin = False
        if settings.admin_group_dn:
            group = escape_filter_chars(settings.admin_group_dn)
            is_admin = conn.search(
                entry.dn,
                f"(memberOf={group})",
                search_scope=BASE,
                attributes=["1.1"],
                size_limit=1,
                time_limit=5,
            )
            if (conn.result or {}).get("result") != 0:
                raise DirectoryUnavailable(
                    "Active Directory group lookup failed.",
                )
        return DirectoryIdentity(entry.object_guid, entry.upn, is_admin)


def _is_upn(value: str) -> bool:
    name, separator, domain = value.partition("@")
    return bool(
        separator
        and name
        and domain
        and "@" not in domain
        and len(value) <= 256
        and not any(char.isspace() or ord(char) < 32 for char in value),
    )
