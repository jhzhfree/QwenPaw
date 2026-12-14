# -*- coding: utf-8 -*-
"""App sessions support manifest IDs and explicit registered prefixes."""

import time
from unittest.mock import Mock
from uuid import uuid4

from fastapi import Request, Response

from qwenpaw.hub.ad_auth import DirectoryIdentity
from qwenpaw.hub.auth import HubAuthService
from qwenpaw.hub.credentials import TenantCredentialVault
from qwenpaw.hub.pawapp_access import issue_session, read_session
from tests.unit.hub.factories import runtime_record


def test_session_uses_registered_prefix_and_safe_cookie(tmp_path):
    app_id = "应用_App; HttpOnly=false"
    database = tmp_path / "hub.db"
    auth = HubAuthService(
        database,
        TenantCredentialVault(
            database,
            tmp_path / "key",
        ),
    )
    user, _ = auth.register("owner", "safe-password")
    record = runtime_record(tmp_path, owner_user_id=user.user_id)
    response = Response()
    parent_expiry = int(time.time()) + 60
    issue_session(
        auth,
        user,
        record,
        app_id,
        response,
        secure=False,
        prefixes=["app-api"],
        parent_expires_at=parent_expiry,
    )
    cookie = response.headers["set-cookie"].split(";", 1)[0]
    assert app_id not in response.headers["set-cookie"]
    assert "HttpOnly=false" not in response.headers["set-cookie"]
    assert len(response.headers.getlist("set-cookie")) == 1
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/api/app-api/file",
            "headers": [(b"cookie", cookie.encode())],
        },
    )
    session = read_session(auth, request, "app-api/file")
    assert session is not None
    assert session[1]["exp"] == parent_expiry
    assert read_session(auth, request, "app-api-other/file") is None
    assert read_session(auth, request, "agents/memory/backends") is None
    assert read_session(auth, request, "app-api/../agents") is None
    assert read_session(auth, request, "app-api/%2e%2e/agents") is None
    token = next(iter(request.cookies.values()))
    assert auth.verify_token(token) is None
    tampered = Request(
        {
            **request.scope,
            "headers": [(b"cookie", f"{cookie}a".encode())],
        },
    )
    assert read_session(auth, tampered, "app-api/file") is None
    request.scope["method"] = "POST"
    assert read_session(auth, request, "app-api/file") is None


def test_scoped_cookie_is_revoked_when_directory_access_ends(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("QWENPAW_HUB_AD_READER_UPN", "reader@example.test")
    monkeypatch.setattr("qwenpaw.hub.auth._AD_SESSION_RECHECK_SECONDS", 0)
    identity = DirectoryIdentity(uuid4(), "member@example.test", False)
    lookup = Mock(return_value=identity)
    monkeypatch.setattr(
        "qwenpaw.hub.auth.ActiveDirectory.lookup_identity",
        lookup,
    )
    monkeypatch.setattr(
        "qwenpaw.hub.auth.ActiveDirectory.authenticate",
        Mock(return_value=identity),
    )
    db = tmp_path / "hub.db"
    auth = HubAuthService(db, TenantCredentialVault(db, tmp_path / "key"))
    user, token = auth.authenticate(identity.upn, "password")
    record = runtime_record(tmp_path, owner_user_id=user.user_id)
    response = Response()
    issue_session(
        auth,
        user,
        record,
        "test-app",
        response,
        secure=False,
        prefixes=["app-api"],
        parent_expires_at=auth.verify_session(token).expires_at,
    )
    cookie = response.headers["set-cookie"].split(";", 1)[0]
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/api/app-api/file",
            "headers": [(b"cookie", cookie.encode())],
        },
    )

    assert read_session(auth, request, "app-api/file") is not None
    lookup.return_value = None
    assert read_session(auth, request, "app-api/file") is None
    assert auth.verify_token(token) is None
