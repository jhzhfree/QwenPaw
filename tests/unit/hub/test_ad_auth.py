# -*- coding: utf-8 -*-
"""Exercise AD identity verification at the LDAP transport boundary."""

import ssl
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest

from qwenpaw.hub import ad_auth

GUID = UUID("f947052d-716b-4be4-ac41-f34a9311eae7")


def test_ldaps_authenticates_exact_directory_entry_and_reads_admin_group(
    monkeypatch,
):
    monkeypatch.setenv("QWENPAW_HUB_AD_URL", "ldaps://dc.example.test:1636")
    monkeypatch.setenv("QWENPAW_HUB_AD_BASE_DN", "DC=example,DC=test")
    monkeypatch.setenv("QWENPAW_HUB_AD_CA_FILE", "/example/ca.pem")
    group = "CN=Hub Admins,DC=example,DC=test"
    dn = "CN=Test User,DC=example,DC=test"
    monkeypatch.setenv("QWENPAW_HUB_AD_ADMIN_GROUP_DN", group)
    connection = Mock()
    connection.result = {"result": 0}
    connection.entries = [
        SimpleNamespace(
            entry_dn=dn,
            entry_raw_attributes={
                "objectGUID": [GUID.bytes_le],
                "userPrincipalName": [b"a*b@example.test"],
                "userAccountControl": [b"512"],
            },
        ),
    ]
    connection.search.return_value = True
    transport = Mock(return_value=connection)
    tls = Mock()
    server = Mock()
    monkeypatch.setattr(ad_auth, "Connection", transport)
    monkeypatch.setattr(ad_auth, "Server", server)
    monkeypatch.setattr(ad_auth, "Tls", tls)

    directory = ad_auth.ActiveDirectory()
    assert directory.authenticate("A*B@example.test", "password") == (
        ad_auth.DirectoryIdentity(GUID, "a*b@example.test", True)
    )
    tls.assert_called_with(
        validate=ssl.CERT_REQUIRED,
        ca_certs_file="/example/ca.pem",
        sni="dc.example.test",
    )
    assert server.call_args.args == ("dc.example.test",)
    assert server.call_args.kwargs["port"] == 1636
    assert server.call_args.kwargs["use_ssl"]
    assert transport.call_args.kwargs["auto_referrals"] is False
    searches = connection.search.call_args_list
    assert r"userPrincipalName=A\2aB@example.test" in searches[0].args[1]
    assert searches[1].args == (dn, f"(memberOf={group})")
    connection.rebind.assert_called_once_with(user=dn, password="password")
    connection.unbind.assert_called_once()

    connection.rebind.reset_mock()
    connection.entries[0].entry_raw_attributes["userAccountControl"] = [b"514"]
    assert directory.authenticate("a*b@example.test", "password") is None
    connection.rebind.assert_not_called()


def test_directory_refuses_plaintext_and_empty_password(monkeypatch):
    monkeypatch.setenv("QWENPAW_HUB_AD_URL", "ldap://dc.example.test")
    monkeypatch.setenv("QWENPAW_HUB_AD_BASE_DN", "DC=example,DC=test")
    transport = Mock()
    monkeypatch.setattr(ad_auth, "Connection", transport)
    directory = ad_auth.ActiveDirectory()

    assert directory.authenticate("member@example.test", "") is None
    assert directory.authenticate("wrong-user-format", "password") is None
    with pytest.raises(ad_auth.DirectoryUnavailable):
        directory.authenticate("member@example.test", "password")
    transport.assert_not_called()


def test_session_reader_searches_by_binary_guid_and_denies_disabled_user(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("QWENPAW_HUB_AD_URL", "ldaps://dc.example.test")
    monkeypatch.setenv("QWENPAW_HUB_AD_BASE_DN", "DC=example,DC=test")
    reader = "reader@example.test"
    secret = tmp_path / "reader-secret"
    secret.write_text("test-password\n", encoding="utf-8")
    monkeypatch.setenv("QWENPAW_HUB_AD_READER_UPN", reader)
    monkeypatch.setenv("QWENPAW_HUB_AD_READER_PASSWORD_FILE", str(secret))
    attributes = {
        "objectGUID": [GUID.bytes_le],
        "userPrincipalName": [b"renamed@example.test"],
        "userAccountControl": [b"512"],
        "accountExpires": [b"0"],
    }
    connection = Mock()
    connection.entries = [
        SimpleNamespace(
            entry_dn="CN=Test User",
            entry_raw_attributes=attributes,
        ),
    ]
    connection_factory = Mock(return_value=connection)
    monkeypatch.setattr(ad_auth, "Connection", connection_factory)
    directory = ad_auth.ActiveDirectory()

    assert directory.lookup_identity(GUID) == ad_auth.DirectoryIdentity(
        GUID,
        "renamed@example.test",
        False,
    )
    escaped_guid = "".join(f"\\{byte:02x}" for byte in GUID.bytes_le)
    assert (
        f"(objectGUID={escaped_guid})" in connection.search.call_args.args[1]
    )
    assert connection_factory.call_args.kwargs["user"] == reader
    assert connection_factory.call_args.kwargs["password"] == "test-password"
    connection.rebind.assert_not_called()
    connection.unbind.assert_called_once()

    assert directory.authenticate(reader.upper(), "test-password") is None
    attributes["userAccountControl"] = [b"514"]
    assert directory.lookup_identity(GUID) is None
    attributes["userAccountControl"] = [b"512"]
    attributes["accountExpires"] = [b"1"]
    assert directory.lookup_identity(GUID) is None

    monkeypatch.delenv("QWENPAW_HUB_AD_READER_PASSWORD_FILE")
    assert directory.session_checks_enabled()
    with pytest.raises(ad_auth.DirectoryUnavailable, match="session reader"):
        directory.lookup_identity(GUID)
