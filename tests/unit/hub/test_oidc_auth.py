# -*- coding: utf-8 -*-
"""Browser federation, AD identity continuity and session revocation."""

from __future__ import annotations

import base64
import hashlib
import json
import time
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, Mock
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import jwt
import pytest
from click.testing import CliRunner
from cryptography.hazmat.primitives.asymmetric import rsa

from qwenpaw.cli.hub_maintenance_cmd import hub_maintenance
from qwenpaw.hub.ad_auth import (
    ActiveDirectory,
    DirectoryIdentity,
    DirectoryUnavailable,
)
from qwenpaw.hub.config import (
    AccessSecurityConfig,
    ControlPlaneConfig,
    HubConfig,
    RateLimitConfig,
)
from qwenpaw.hub.oidc_auth import (
    CALLBACK_PATH,
    OIDC_PATH,
    START_PATH,
    OidcLogin,
    OidcSettings,
    OidcUnavailable,
)
from tests.unit.hub.test_control_app import _client, _headers

_HUB = "https://hub.example.test"
_ISSUER = "https://sso.example.test/realm"
_CLIENT = "enterprise hub"
_SECRET = "fixture:+ secret"
_COOKIE = "__Host-qwenpaw-oidc"
_FINISH = OIDC_PATH + "/finish"
_REVOKE = "/api/auth/sessions/revoke"


class Provider:
    def __init__(self):
        self.key = rsa.generate_private_key(
            public_exponent=65537,
            key_size=2048,
        )
        self.guid = uuid4()
        self.responses = {}
        self.parameters = {}
        self.claim_overrides = {}
        self.omit_claims = ()
        self.header_overrides = {}
        self.calls = []
        self.kid = "fixture-key"
        self.password_login_enabled = True
        self.raw_token = ""

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append((request.method, str(request.url)))
        if str(request.url) in self.responses:
            return self.responses[str(request.url)](request)
        if request.url.path == "/token":
            form = {
                key: values[0]
                for key, values in parse_qs(request.content.decode()).items()
            }
            assert form["grant_type"] == "authorization_code"
            assert form["code"] == "issued-code"
            assert form["redirect_uri"] == self.parameters["redirect_uri"]
            challenge = (
                base64.urlsafe_b64encode(
                    hashlib.sha256(form["code_verifier"].encode()).digest(),
                )
                .decode()
                .rstrip("=")
            )
            assert challenge == self.parameters["code_challenge"]
            assert (
                request.headers["Authorization"]
                == "Basic "
                + base64.b64encode(
                    b"enterprise+hub:fixture%3A%2B+secret",
                ).decode()
            )
            now = int(time.time())
            claims = {
                "iss": _ISSUER,
                "aud": _CLIENT,
                "iat": now,
                "exp": now + 300,
                "nonce": self.parameters["nonce"],
                "sub": "provider-account",
                "ad_object_guid": str(self.guid),
                "email": "untrusted@example.test",
                "role": "admin",
                "groups": ["fake-admins"],
                **self.claim_overrides,
            }
            for claim in self.omit_claims:
                claims.pop(claim)
            self.raw_token = jwt.encode(
                claims,
                self.key,
                algorithm="RS256",
                headers={"kid": self.kid, **self.header_overrides},
            )
            return httpx.Response(
                200,
                json={
                    "id_token": self.raw_token,
                    "access_token": "fixture-provider-access",
                    "refresh_token": "fixture-provider-refresh",
                },
            )
        assert request.url.path == "/jwks"
        key = jwt.algorithms.RSAAlgorithm.to_jwk(
            self.key.public_key(),
            as_dict=True,
        )
        return httpx.Response(
            200,
            json={"keys": [{**key, "kid": self.kid, "use": "sig"}]},
        )


@pytest.fixture
def provider():
    return Provider()


def configure(
    tmp_path: Path,
    monkeypatch,
    provider: Provider,
    **overrides,
) -> dict:
    key_path = tmp_path / "oidc-client-secret"
    key_path.write_text(_SECRET + "\n")
    reader = tmp_path / "ad-reader-password"
    reader.write_text("fixture-directory-reader\n")
    config = tmp_path / "oidc.json"
    settings = {
        "issuer": _ISSUER,
        "authorization_endpoint": "https://sso.example.test/authorize",
        "token_endpoint": "https://sso.example.test/token",
        "jwks_uri": "https://sso.example.test/jwks",
        "client_id": _CLIENT,
        "client_secret_file": str(key_path),
        "password_login_enabled": provider.password_login_enabled,
        **overrides,
    }
    config.write_text(json.dumps(settings))
    env = {
        "QWENPAW_HUB_OIDC_CONFIG_FILE": str(config),
        "QWENPAW_HUB_AD_URL": "ldaps://directory.example.test",
        "QWENPAW_HUB_AD_BASE_DN": "DC=example,DC=test",
        "QWENPAW_HUB_AD_ADMIN_GROUP_DN": "CN=Operators,DC=example,DC=test",
        "QWENPAW_HUB_AD_READER_UPN": "reader@example.test",
        "QWENPAW_HUB_AD_READER_PASSWORD_FILE": str(reader),
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return settings


@contextmanager
def app_client(tmp_path, provider, *, base=_HUB, security=None):
    config = HubConfig(
        control_plane=ControlPlaneConfig(
            public_base_url=base,
            security=security or AccessSecurityConfig(),
        ),
    )
    with _client(
        tmp_path,
        hub_config=config,
        oidc_transport=httpx.MockTransport(provider),
    ) as client:
        client.base_url = base
        yield client


def start(
    client,
    provider,
    destination="/hub/admin?section=enterprise#details",
):
    res = client.get(
        START_PATH,
        params={"redirect": destination},
        follow_redirects=False,
    )
    assert res.status_code == 303
    provider.parameters = {
        key: values[0]
        for key, values in parse_qs(
            urlsplit(res.headers["location"]).query,
        ).items()
    }
    return res


def callback(client, provider, **params):
    return client.get(
        CALLBACK_PATH,
        params={
            "state": provider.parameters["state"],
            "code": "issued-code",
            **params,
        },
        follow_redirects=False,
    )


def finish(client, origin=_HUB):
    return client.post(_FINISH, headers={"Origin": origin})


def test_oidc_preserves_ad_user_and_uses_live_role(
    tmp_path,
    monkeypatch,
    provider,
):
    configure(tmp_path, monkeypatch, provider)
    employee = DirectoryIdentity(provider.guid, "alice@example.test", False)
    lookup = Mock(return_value=employee)
    monkeypatch.setattr(ActiveDirectory, "lookup_identity", lookup)
    monkeypatch.setattr(
        ActiveDirectory,
        "authenticate",
        Mock(return_value=employee),
    )
    with app_client(tmp_path, provider) as client:
        password_login = client.post(
            "/api/auth/login",
            json={
                "username": employee.upn,
                "password": "fixture-password",
                "auth_source": "ad",
            },
        ).json()
        status = client.get("/api/auth/status").json()
        assert status["auth_sources"] == ["ad"]
        assert status["oidc"] == {
            "start_url": _HUB + START_PATH,
            "password_login_enabled": True,
        }
        lookup.return_value = replace(employee, upn="renamed@example.test")
        begin = start(client, provider)
        first_cookie = client.cookies.get(_COOKIE)
        assert all(
            flag in begin.headers["Set-Cookie"]
            for flag in (
                "HttpOnly",
                "Secure",
                "SameSite=lax",
                "Path=/",
                "Max-Age=300",
            )
        )
        assert "Domain=" not in begin.headers["Set-Cookie"]
        assert begin.headers["Cache-Control"] == "no-store"
        assert begin.headers["Referrer-Policy"] == "no-referrer"
        assert provider.parameters["scope"] == "openid"
        assert provider.parameters["response_type"] == "code"
        assert provider.parameters["code_challenge_method"] == "S256"
        assert provider.parameters["state"] != provider.parameters["nonce"]
        assert first_cookie != provider.parameters["state"]
        assert provider.parameters["redirect_uri"] == _HUB + CALLBACK_PATH
        assert not provider.calls
        response = callback(client, provider, iss=_ISSUER)
        assert response.headers["location"] == f"{_HUB}/login?sso=complete"
        assert "Max-Age=45" in response.headers["Set-Cookie"]
        assert client.cookies.get(_COOKIE) != first_cookie
        assert (
            finish(client, "https://another.example.test").status_code == 403
        )
        assert client.post(_FINISH).status_code == 403
        signed = finish(client)
        assert signed.status_code == 200
        assert signed.headers["Cache-Control"] == "no-store"
        assert "Max-Age=0" in signed.headers["Set-Cookie"]
        assert finish(client).status_code == 401
        account = signed.json()["user"]
        assert account["user_id"] == password_login["user"]["user_id"]
        assert account["username"] == "renamed@example.test"
        assert account["auth_source"] == "ad"
        assert account["role"] == "user"
        assert account["profile"] == password_login["user"]["profile"]
        assert (
            signed.json()["redirect"]
            == "/hub/admin?section=enterprise#details"
        )
        assert (
            client.get(
                "/api/auth/verify",
                headers=_headers(signed.json()["token"]),
            ).status_code
            == 200
        )
        for marker in (
            "fixture-provider-access",
            "fixture-provider-refresh",
            provider.raw_token,
            _SECRET,
        ):
            assert marker not in signed.text and marker not in str(
                response.headers,
            )
        assert (
            callback(client, provider)
            .headers["location"]
            .endswith("sso=rejected")
        )
        assert provider.calls == [
            ("POST", "https://sso.example.test/token"),
            ("GET", "https://sso.example.test/jwks"),
        ]


@pytest.mark.parametrize(
    ("returned", "role", "status"),
    [
        ("member", "user", 200),
        ("admin", "admin", 200),
        ("disabled", None, 403),
        ("mismatched", None, 403),
        ("outage", None, 503),
    ],
)
def test_online_directory_is_authoritative_at_finish(
    tmp_path,
    monkeypatch,
    provider,
    returned,
    role,
    status,
):
    configure(tmp_path, monkeypatch, provider)
    identity = DirectoryIdentity(
        uuid4() if returned == "mismatched" else provider.guid,
        "employee@example.test",
        returned == "admin",
    )
    lookup = Mock(return_value=None if returned == "disabled" else identity)
    if returned == "outage":
        lookup.side_effect = DirectoryUnavailable(
            "private-directory-diagnostic",
        )
    monkeypatch.setattr(ActiveDirectory, "lookup_identity", lookup)
    with app_client(tmp_path, provider) as client:
        start(client, provider)
        assert (
            callback(client, provider)
            .headers["location"]
            .endswith("sso=complete")
        )
        assert not lookup.called
        reply = finish(client)
        assert reply.status_code == status
        lookup.assert_called_once_with(provider.guid)
        assert "private-directory-diagnostic" not in reply.text
        assert finish(client).status_code == 401
        if role:
            assert reply.json()["user"]["role"] == role
        else:
            assert "token" not in reply.json()
            assert client.app.state.auth_service.user_count() == 0


@pytest.mark.parametrize(
    "invalid_claim",
    [
        {"iss": "https://wrong.example.test"},
        {"aud": "other_client"},
        {"aud": [_CLIENT, "another_client"]},
        {"azp": "another_client"},
        {"nonce": "different-browser"},
        {"nonce": None},
        {"iat": "100"},
        {"iat": 9_999_999_999},
        {"exp": 1},
        {"nbf": 9_999_999_999},
        {"sub": ""},
        {"ad_object_guid": None},
        {"ad_object_guid": "alice@example.test"},
        {"ad_object_guid": "00000000-0000-0000-0000-000000000000"},
    ],
)
def test_invalid_signed_identity_cannot_create_account(
    tmp_path,
    monkeypatch,
    provider,
    invalid_claim,
):
    configure(tmp_path, monkeypatch, provider)
    provider.claim_overrides = invalid_claim
    lookup = Mock()
    monkeypatch.setattr(ActiveDirectory, "lookup_identity", lookup)
    with app_client(tmp_path, provider) as client:
        start(client, provider)
        result = callback(client, provider)
        assert result.headers["location"] == _HUB + "/login?sso=rejected"
        assert "Max-Age=0" in result.headers["Set-Cookie"]
        assert finish(client).status_code == 401
        assert not lookup.called


@pytest.mark.parametrize(
    "missing",
    ["iss", "aud", "sub", "iat", "exp", "nonce", "ad_object_guid"],
)
def test_required_claim_cannot_be_omitted(
    tmp_path,
    monkeypatch,
    provider,
    missing,
):
    configure(tmp_path, monkeypatch, provider)
    provider.omit_claims = (missing,)
    with app_client(tmp_path, provider) as client:
        start(client, provider)
        assert (
            callback(client, provider)
            .headers["location"]
            .endswith("sso=rejected")
        )


@pytest.mark.parametrize(
    "header",
    [
        {"kid": ""},
        {"typ": "at+jwt"},
        {"jku": "https://other.example.test/keys"},
        {"x5u": "https://other.example.test/keys"},
        {"crit": ["future-extension"]},
    ],
)
def test_token_cannot_choose_its_own_verifier(
    tmp_path,
    monkeypatch,
    provider,
    header,
):
    configure(tmp_path, monkeypatch, provider)
    provider.header_overrides = header
    with app_client(tmp_path, provider) as client:
        start(client, provider)
        assert (
            callback(client, provider)
            .headers["location"]
            .endswith("sso=rejected")
        )
        assert all(
            address.startswith("https://sso.example.test/")
            for _, address in provider.calls
        )


@pytest.mark.parametrize(
    "bad_keys",
    ["duplicate", "unknown", "bad_signature", "weak", "private", "wrong_use"],
)
def test_only_current_unique_public_signing_key_works(
    tmp_path,
    monkeypatch,
    provider,
    bad_keys,
):
    configure(tmp_path, monkeypatch, provider)
    if bad_keys == "weak":
        provider.key = rsa.generate_private_key(
            public_exponent=65537,
            key_size=1024,
        )
    pub = provider.key.public_key()
    if bad_keys == "bad_signature":
        pub = rsa.generate_private_key(
            public_exponent=65537,
            key_size=2048,
        ).public_key()
    key = jwt.algorithms.RSAAlgorithm.to_jwk(pub, as_dict=True)
    key["kid"] = "unknown" if bad_keys == "unknown" else provider.kid
    if bad_keys == "private":
        key["d"] = "eA"
    if bad_keys == "wrong_use":
        key["use"] = "enc"
    keys = [key, key] if bad_keys == "duplicate" else [key]
    provider.responses["https://sso.example.test/jwks"] = lambda _: (
        httpx.Response(200, json={"keys": keys})
    )
    with app_client(tmp_path, provider) as client:
        start(client, provider)
        assert (
            callback(client, provider)
            .headers["location"]
            .endswith("sso=rejected")
        )
        assert finish(client).status_code == 401


@pytest.mark.parametrize(
    "problem",
    ["timeout", "redirect", "oversized", "bad_json", "unavailable"],
)
def test_provider_failure_is_bounded_and_safe(
    tmp_path,
    monkeypatch,
    provider,
    problem,
):
    configure(tmp_path, monkeypatch, provider)

    def unavailable(request):
        if problem == "timeout":
            raise httpx.ReadTimeout("private-message", request=request)
        if problem == "redirect":
            return httpx.Response(
                307,
                headers={"Location": "https://unknown.example.test/token"},
            )
        if problem == "oversized":
            return httpx.Response(200, content=b"X" * (128 * 1024 + 1))
        if problem == "bad_json":
            return httpx.Response(200, content=b"private-message")
        return httpx.Response(503, json={"error": "private-message"})

    provider.responses["https://sso.example.test/token"] = unavailable
    with app_client(tmp_path, provider) as client:
        start(client, provider)
        result = callback(client, provider)
        assert result.headers["location"].endswith("sso=unavailable")
        assert (
            "private-message" not in result.text
            and "private-message" not in str(result.headers)
        )
        assert finish(client).status_code == 401
        assert provider.calls == [("POST", "https://sso.example.test/token")]


def test_browser_binding_supersession_expiry_and_key_rotation(
    tmp_path,
    monkeypatch,
    provider,
):
    from qwenpaw.hub import oidc_auth

    configure(tmp_path, monkeypatch, provider)
    observed = [1000.0]
    monkeypatch.setattr(
        oidc_auth,
        "time",
        type("Clock", (), {"monotonic": staticmethod(lambda: observed[0])}),
    )
    monkeypatch.setattr(
        ActiveDirectory,
        "lookup_identity",
        Mock(
            return_value=DirectoryIdentity(
                provider.guid,
                "employee@example.test",
                False,
            ),
        ),
    )
    with app_client(tmp_path, provider) as client:
        start(client, provider)
        older = dict(provider.parameters)
        beginning = client.cookies.get(_COOKIE)
        client.cookies.clear()
        assert (
            callback(client, provider)
            .headers["location"]
            .endswith("sso=rejected")
        )
        client.cookies.set(_COOKIE, beginning, domain="hub.example.test")
        start(client, provider)
        assert (
            callback(client, provider, state=older["state"])
            .headers["location"]
            .endswith("sso=rejected")
        )
        observed[0] += 301
        assert (
            callback(client, provider)
            .headers["location"]
            .endswith("sso=rejected")
        )
        assert not provider.calls
        start(client, provider)
        provider.key = rsa.generate_private_key(
            public_exponent=65537,
            key_size=2048,
        )
        provider.kid = "rotated"
        assert (
            callback(client, provider)
            .headers["location"]
            .endswith("sso=complete")
        )
        observed[0] += 46
        assert finish(client).status_code == 401
        start(client, provider)
        assert (
            callback(client, provider)
            .headers["location"]
            .endswith("sso=complete")
        )
        assert finish(client).status_code == 200


@pytest.mark.parametrize(
    "destination",
    [
        "https://elsewhere.test",
        "//elsewhere.test",
        "/%2Felsewhere.test",
        "/\\elsewhere.test",
        "/%0Aelsewhere.test",
    ],
)
def test_destination_is_local(tmp_path, monkeypatch, provider, destination):
    configure(tmp_path, monkeypatch, provider)
    monkeypatch.setattr(
        ActiveDirectory,
        "lookup_identity",
        Mock(
            return_value=DirectoryIdentity(
                provider.guid,
                "employee@example.test",
                False,
            ),
        ),
    )
    with app_client(tmp_path, provider) as client:
        start(client, provider, destination)
        assert (
            callback(client, provider)
            .headers["location"]
            .endswith("sso=complete")
        )
        assert finish(client).json()["redirect"] == "/chat"


def test_callback_rejects_ambiguous_or_denied_response(
    tmp_path,
    monkeypatch,
    provider,
):
    configure(tmp_path, monkeypatch, provider)
    with app_client(tmp_path, provider) as client:
        start(client, provider)
        state = provider.parameters["state"]
        ambiguous = client.get(
            f"{CALLBACK_PATH}?state={state}&code=first&code=second",
            follow_redirects=False,
        )
        assert ambiguous.headers["location"].endswith("sso=rejected")
        assert (
            callback(client, provider, iss="https://wrong.example.test")
            .headers["location"]
            .endswith("sso=rejected")
        )
        start(client, provider)
        assert (
            callback(
                client,
                provider,
                error="access_denied",
                error_description=_SECRET,
            )
            .headers["location"]
            .endswith("sso=rejected")
        )
        assert not provider.calls


def test_configuration_default_and_https_requirements(
    tmp_path,
    monkeypatch,
    provider,
):
    monkeypatch.delenv("QWENPAW_HUB_OIDC_CONFIG_FILE", raising=False)
    assert OidcLogin.from_environment(None) is None
    settings = configure(tmp_path, monkeypatch, provider)
    for invalid in ("http://hub.example.test", None):
        with pytest.raises(ValueError, match="Invalid Hub OIDC setup"):
            OidcLogin.from_environment(invalid)
    for endpoint in (
        "file:///tmp/key",
        "https://login@example.test",
        "https://example.test/?secret=123",
        "https://example.test/#key",
    ):
        with pytest.raises(ValueError):
            OidcSettings.model_validate({**settings, "jwks_uri": endpoint})
    monkeypatch.delenv("QWENPAW_HUB_AD_READER_UPN")
    with pytest.raises(ValueError, match="Invalid Hub OIDC setup"):
        OidcLogin.from_environment(_HUB)


def test_pending_flows_remain_bounded_and_restart_invalidates_them(
    tmp_path,
    monkeypatch,
    provider,
):
    from qwenpaw.hub import oidc_auth

    configure(tmp_path, monkeypatch, provider)
    monkeypatch.setattr(oidc_auth, "_MAX_FLOWS", 1)
    original = OidcLogin.from_environment(_HUB)
    ticket, target = original.start("", "/hub")
    state = parse_qs(urlsplit(target).query)["state"][0]
    with pytest.raises(OidcUnavailable):
        original.start("", "/hub")
    restarted = OidcLogin.from_environment(_HUB)
    assert restarted.take_authorization(ticket, state) is None
    in_flight = original.take_authorization(ticket, state)
    assert in_flight is not None
    assert original.take_authorization(ticket, state) is None
    second_ticket, second_target = original.start(ticket, "/hub")
    assert not original.complete_authorization(ticket, in_flight)
    second_state = parse_qs(urlsplit(second_target).query)["state"][0]
    second = original.take_authorization(second_ticket, second_state)
    assert second is not None
    assert original.complete_authorization(second_ticket, second)


def test_reverse_proxy_prefix_is_pinned_in_redirects(
    tmp_path,
    monkeypatch,
    provider,
):
    configure(tmp_path, monkeypatch, provider)
    public = _HUB + "/office"
    config = HubConfig(
        control_plane=ControlPlaneConfig(public_base_url=public),
    )
    with _client(
        tmp_path,
        hub_config=config,
        oidc_transport=httpx.MockTransport(provider),
    ) as client:
        client.base_url = _HUB
        status = client.get("/api/auth/status").json()
        assert status["oidc"]["start_url"] == public + START_PATH
        start(client, provider)
        assert provider.parameters["redirect_uri"] == public + CALLBACK_PATH
        assert (
            callback(client, provider).headers["location"]
            == public + "/login?sso=complete"
        )


def test_directory_demotion_and_disablement_revoke_federated_sessions(
    tmp_path,
    monkeypatch,
    provider,
):
    configure(tmp_path, monkeypatch, provider)
    monkeypatch.setattr("qwenpaw.hub.auth._AD_SESSION_RECHECK_SECONDS", 0)
    employee = DirectoryIdentity(provider.guid, "alice@example.test", True)
    lookup = Mock(return_value=employee)
    monkeypatch.setattr(ActiveDirectory, "lookup_identity", lookup)
    with app_client(tmp_path, provider) as client:
        start(client, provider)
        assert (
            callback(client, provider)
            .headers["location"]
            .endswith("sso=complete")
        )
        admin = finish(client).json()
        assert admin["user"]["role"] == "admin"
        lookup.return_value = replace(employee, is_admin=False)
        assert (
            client.get(
                "/api/hub/me",
                headers=_headers(admin["token"]),
            ).status_code
            == 401
        )
        start(client, provider)
        assert (
            callback(client, provider)
            .headers["location"]
            .endswith("sso=complete")
        )
        member = finish(client).json()
        assert member["user"]["role"] == "user"
        assert member["user"]["user_id"] == admin["user"]["user_id"]
        lookup.return_value = None
        assert (
            client.get(
                "/api/hub/me",
                headers=_headers(member["token"]),
            ).status_code
            == 401
        )
        assert not client.app.state.auth_service.current_workload_user(
            member["user"]["user_id"],
        )


def test_oidc_disabled_routes_compatible(tmp_path, monkeypatch):
    monkeypatch.delenv("QWENPAW_HUB_OIDC_CONFIG_FILE", raising=False)
    with _client(tmp_path) as client:
        assert "oidc" not in client.get("/api/auth/status").json()
        assert client.get(START_PATH).status_code == 404
        assert client.get(CALLBACK_PATH).status_code == 404
        assert finish(client).status_code == 404


def test_enforced_oidc_ignores_password_and_honors_ip_policy(
    tmp_path,
    monkeypatch,
    provider,
):
    provider.password_login_enabled = False
    configure(tmp_path, monkeypatch, provider)
    password = Mock()
    monkeypatch.setattr(ActiveDirectory, "authenticate", password)
    lookup = Mock(
        return_value=DirectoryIdentity(
            provider.guid,
            "employee@example.test",
            True,
        ),
    )
    monkeypatch.setattr(ActiveDirectory, "lookup_identity", lookup)
    security = AccessSecurityConfig(
        login_rate_limit=RateLimitConfig(
            max_attempts=2,
            window_seconds=60,
            block_seconds=30,
        ),
    )
    with app_client(tmp_path, provider, security=security) as client:
        assert (
            client.get("/api/auth/status").json()["oidc"][
                "password_login_enabled"
            ]
            is False
        )
        assert (
            client.post(
                "/api/auth/login",
                json={
                    "username": "employee@example.test",
                    "password": "fixture",
                },
            ).status_code
            == 403
        )
        assert not password.called
        start(client, provider)
        start(client, provider)
        denied = client.get(START_PATH, follow_redirects=False)
        assert (
            denied.status_code == 429
            and int(denied.headers["Retry-After"]) >= 1
        )
        assert (
            callback(client, provider)
            .headers["location"]
            .endswith("sso=complete")
        )
        signed = finish(client)
        assert signed.status_code == 200
        admin = _headers(signed.json()["token"])
        settings = client.get("/api/hub/admin/settings", headers=admin).json()
        settings["config"]["control_plane"][
            "public_base_url"
        ] = "https://elsewhere.example.test"
        assert (
            client.put(
                "/api/hub/admin/settings",
                headers=admin,
                json={
                    "config": settings["config"],
                    "revision": settings["revision"],
                },
            ).status_code
            == 409
        )
        start(client, provider)


def test_revoke_oidc_and_password_sessions_and_preserve_other_user(
    tmp_path,
    monkeypatch,
    provider,
):
    configure(tmp_path, monkeypatch, provider)
    alice = DirectoryIdentity(provider.guid, "alice@example.test", True)
    bob = DirectoryIdentity(uuid4(), "bob@example.test", False)
    employees = {alice.object_guid: alice, bob.object_guid: bob}
    monkeypatch.setattr(
        ActiveDirectory,
        "lookup_identity",
        Mock(side_effect=employees.get),
    )
    monkeypatch.setattr(
        ActiveDirectory,
        "authenticate",
        Mock(side_effect=lambda upn, _: alice if upn == alice.upn else bob),
    )
    with app_client(tmp_path, provider) as client:
        alice_password = client.post(
            "/api/auth/login",
            json={"username": alice.upn, "password": "fixture"},
        ).json()
        bob_password = client.post(
            "/api/auth/login",
            json={"username": bob.upn, "password": "fixture"},
        ).json()
        start(client, provider)
        assert (
            callback(client, provider)
            .headers["location"]
            .endswith("sso=complete")
        )
        federated = finish(client).json()
        assert (
            federated["user"]["user_id"] == alice_password["user"]["user_id"]
        )
        headers = _headers(federated["token"])
        state = client.app.state
        auth = state.auth_service
        session = auth.verify_session(federated["token"])
        turn = auth.read_token_payload(federated["token"])
        assert client.post(_REVOKE).status_code == 401
        result = client.post(
            _REVOKE,
            headers=headers,
            json={"user_id": bob_password["user"]["user_id"]},
        )
        assert (
            result.status_code == 204
            and result.headers["Cache-Control"] == "no-store"
        )
        assert client.get("/api/hub/me", headers=headers).status_code == 401
        assert (
            client.get(
                "/api/hub/me",
                headers=_headers(alice_password["token"]),
            ).status_code
            == 401
        )
        assert auth.refresh_session(session) is None
        assert auth.session_from_payload(turn) is None
        assert (
            auth.current_workload_user(session.user.user_id).token_version
            == session.user.token_version + 1
        )
        assert (
            client.get(
                "/api/hub/me",
                headers=_headers(bob_password["token"]),
            ).status_code
            == 200
        )
        start(client, provider)
        assert (
            callback(client, provider)
            .headers["location"]
            .endswith("sso=complete")
        )
        signed = finish(client).json()
        assert signed["user"]["user_id"] == federated["user"]["user_id"]
        admin = _headers(signed["token"])
        audit = client.get(
            "/api/hub/admin/audit",
            params={"action": "auth.oidc_login"},
            headers=admin,
        ).text
        assert "auth.oidc_login" in audit
        assert provider.raw_token not in audit and _SECRET not in audit
        assert (
            "auth.revoke_sessions"
            in client.get("/api/hub/admin/audit", headers=admin).text
        )


def test_local_sessions_can_be_revoked_without_configuring_oidc(
    tmp_path,
    monkeypatch,
):
    from tests.unit.hub.test_control_app import _register

    monkeypatch.delenv("QWENPAW_HUB_OIDC_CONFIG_FILE", raising=False)
    with _client(tmp_path) as client:
        token = _register(client, "owner")
        assert (
            client.get("/api/hub/me", headers=_headers(token)).status_code
            == 200
        )
        assert client.post(_REVOKE, headers=_headers(token)).status_code == 204
        assert (
            client.get("/api/hub/me", headers=_headers(token)).status_code
            == 401
        )
        assert client.post(_REVOKE, headers=_headers(token)).status_code == 401


def test_offline_preflight_reports_oidc_probe_without_secrets(
    tmp_path,
    monkeypatch,
    provider,
):
    configure(tmp_path, monkeypatch, provider)
    config = tmp_path / "hub.yaml"
    config.write_text(
        f"version: 1\ncontrol_plane:\n  public_base_url: {_HUB}\n",
    )
    monkeypatch.setenv("QWENPAW_HUB_DIR", str(tmp_path / "uninitialized"))

    probe = AsyncMock(side_effect=OidcUnavailable(_SECRET))
    monkeypatch.setattr(OidcLogin, "probe", probe)
    runner = CliRunner()
    report = runner.invoke(hub_maintenance, ["check", "--config", str(config)])
    assert json.loads(report.stdout)["oidc"]["key_probe"] == "skipped"
    assert not probe.called
    failed = runner.invoke(
        hub_maintenance,
        ["check", "--config", str(config), "--probe-oidc"],
    )
    assert {
        "code": "OIDC_KEYS_UNAVAILABLE",
        "message": "The configured OIDC key endpoint did not return a usable signing key.",
    } in json.loads(failed.stdout)["issues"]
    assert _SECRET not in failed.output
    assert not (tmp_path / "uninitialized").exists()
