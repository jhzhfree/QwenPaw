# -*- coding: utf-8 -*-
"""Use an enterprise OpenID Provider to authenticate an AD account."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import secrets
import ssl
import time
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import quote_plus, unquote, urlencode, urlsplit
from uuid import UUID

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .ad_auth import ActiveDirectory

OIDC_PATH = "/api/auth/oidc"
CALLBACK_PATH = f"{OIDC_PATH}/callback"
START_PATH = f"{OIDC_PATH}/start"
AUTHORIZATION_SECONDS = 300
HANDOFF_SECONDS = 45
_CONFIG_FILE = "QWENPAW_HUB_OIDC_CONFIG_FILE"
_MAX_FLOWS = 1024
_MAX_DOCUMENT_BYTES = 128 * 1024
_MAX_ID_TOKEN = 16 * 1024


class OidcUnavailable(RuntimeError):
    """The configured identity provider cannot currently be reached."""


class OidcRejected(PermissionError):
    """An authorization response or identity proof was rejected."""


def _https_url(value: str) -> str:
    parsed = urlsplit(value)
    if (
        any(char.isspace() or char == "\\" for char in value)
        or parsed.scheme != "https"
        or not parsed.hostname
        or parsed.port == 0
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(
            "Use an absolute HTTPS URL without credentials, query or fragment.",
        )
    return value


class OidcSettings(BaseModel):
    """Pin the trusted provider and the directory identity claim."""

    model_config = ConfigDict(extra="forbid")

    issuer: str = Field(max_length=2048)
    authorization_endpoint: str = Field(max_length=2048)
    token_endpoint: str = Field(max_length=2048)
    jwks_uri: str = Field(max_length=2048)
    client_id: str = Field(min_length=1, max_length=256)
    client_secret_file: Path
    ad_guid_claim: str = Field(
        default="ad_object_guid",
        pattern=r"^[A-Za-z][A-Za-z0-9_.:-]{0,127}$",
    )
    password_login_enabled: bool = Field(default=True, strict=True)
    ca_file: Path | None = None

    @field_validator(
        "issuer",
        "authorization_endpoint",
        "token_endpoint",
        "jwks_uri",
    )
    @classmethod
    def validate_endpoint(cls, value: str) -> str:
        return _https_url(value)


@dataclass(frozen=True)
class Authorization:
    state: str
    nonce: str
    verifier: str
    destination: str
    expires_at: float
    exchanging: bool = False


@dataclass(frozen=True)
class Handoff:
    directory_guid: UUID
    destination: str
    expires_at: float


def _safe_destination(value: str) -> str:
    if len(value) > 1024:
        return "/chat"
    decoded = unquote(value)
    if (
        not value.startswith("/")
        or decoded.startswith("//")
        or "\\" in decoded
        or any(ord(char) < 32 or ord(char) == 127 for char in decoded)
    ):
        return "/chat"
    return value


def _read_file(path: Path, limit: int) -> bytes:
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("OIDC configuration file exceeds its size limit.")
    return data


class OidcLogin:
    """Keep short-lived browser proofs in this Hub process."""

    def __init__(
        self,
        settings: OidcSettings,
        public_base_url: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.settings = settings
        self.base_url = _https_url(public_base_url).rstrip("/")
        address = httpx.URL(self.base_url)
        self.origin = f"https://{address.netloc.decode('ascii')}"
        self.redirect_uri = f"{self.base_url}{CALLBACK_PATH}"
        secret = (
            _read_file(settings.client_secret_file, 4096)
            .decode()
            .rstrip("\r\n")
        )
        if not secret:
            raise ValueError("OIDC client secret is empty.")
        self._client_auth = httpx.BasicAuth(
            quote_plus(settings.client_id),
            quote_plus(secret),
        )
        self._tls = ssl.create_default_context(cafile=settings.ca_file)
        self._transport = transport
        self._flows: dict[str, Authorization | Handoff] = {}
        self._exchanges = asyncio.Semaphore(8)

    @classmethod
    def from_environment(
        cls,
        public_base_url: str | None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> OidcLogin | None:
        path = os.environ.get(_CONFIG_FILE, "").strip()
        if not path:
            return None
        try:
            if (
                not public_base_url
                or not ActiveDirectory.session_checks_enabled()
            ):
                raise ValueError(
                    "OIDC login requires HTTPS and online AD verification.",
                )
            ActiveDirectory.validate_public_configuration()
            settings = OidcSettings.model_validate_json(
                _read_file(Path(path), 16 * 1024),
            )
            return cls(settings, public_base_url, transport)
        except (OSError, ValueError, TypeError):
            raise ValueError(
                "Invalid Hub OIDC setup. Check HTTPS, the provider configuration, "
                "client secret and AD reader.",
            ) from None

    def _put(self, flow: Authorization | Handoff) -> str:
        now = time.monotonic()
        for key, entry in list(self._flows.items()):
            if entry.expires_at <= now:
                del self._flows[key]
        if len(self._flows) >= _MAX_FLOWS:
            raise OidcUnavailable
        cookie = secrets.token_urlsafe(32)
        self._flows[cookie] = flow
        return cookie

    def start(self, old_cookie: str, destination: str) -> tuple[str, str]:
        self._flows.pop(old_cookie, None)
        flow = Authorization(
            state=secrets.token_urlsafe(32),
            nonce=secrets.token_urlsafe(32),
            verifier=secrets.token_urlsafe(48),
            destination=_safe_destination(destination),
            expires_at=time.monotonic() + AUTHORIZATION_SECONDS,
        )
        challenge = (
            base64.urlsafe_b64encode(
                hashlib.sha256(flow.verifier.encode("ascii")).digest(),
            )
            .decode("ascii")
            .rstrip("=")
        )
        query = urlencode(
            {
                "client_id": self.settings.client_id,
                "response_type": "code",
                "scope": "openid",
                "redirect_uri": self.redirect_uri,
                "state": flow.state,
                "nonce": flow.nonce,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
        )
        return (
            self._put(
                flow,
            ),
            f"{self.settings.authorization_endpoint}?{query}",
        )

    def take_authorization(
        self,
        cookie: str,
        state: str,
    ) -> Authorization | None:
        flow = self._flows.get(cookie)
        if (
            not isinstance(flow, Authorization)
            or flow.state != state
            or flow.exchanging
        ):
            return None
        if flow.expires_at <= time.monotonic():
            del self._flows[cookie]
            return None
        claimed = replace(flow, exchanging=True)
        self._flows[cookie] = claimed
        return claimed

    def complete_authorization(self, cookie: str, flow: Authorization) -> bool:
        if self._flows.get(cookie) is not flow:
            return False
        del self._flows[cookie]
        return flow.expires_at > time.monotonic()

    def handoff(self, flow: Authorization, guid: UUID) -> str:
        return self._put(
            Handoff(
                directory_guid=guid,
                destination=flow.destination,
                expires_at=time.monotonic() + HANDOFF_SECONDS,
            ),
        )

    def finish(self, cookie: str) -> Handoff | None:
        proof = self._flows.get(cookie)
        if not isinstance(proof, Handoff):
            return None
        del self._flows[cookie]
        return proof if proof.expires_at > time.monotonic() else None

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            verify=self._tls,
            transport=self._transport,
            timeout=httpx.Timeout(5, connect=3),
            trust_env=False,
            follow_redirects=False,
            headers={
                "Accept": "application/json",
                "Accept-Encoding": "identity",
            },
        )

    @staticmethod
    async def _document(response: httpx.Response) -> dict:
        if not response.is_success:
            raise OidcUnavailable
        if response.headers.get("Content-Encoding", "identity") != "identity":
            raise OidcUnavailable
        raw = bytearray()
        async for chunk in response.aiter_bytes(chunk_size=16 * 1024):
            if len(raw) + len(chunk) > _MAX_DOCUMENT_BYTES:
                raise OidcUnavailable
            raw.extend(chunk)
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise OidcUnavailable
        return data

    async def _jwks(self, client: httpx.AsyncClient) -> list[dict]:
        async with client.stream("GET", self.settings.jwks_uri) as response:
            data = await self._document(response)
        keys = data.get("keys")
        if (
            not isinstance(keys, list)
            or not 0 < len(keys) <= 64
            or any(not isinstance(key, dict) for key in keys)
        ):
            raise OidcUnavailable
        return keys

    @staticmethod
    def _verification_key(jwk: Mapping) -> RSAPublicKey | None:
        if (
            jwk.get("kty") != "RSA"
            or jwk.get("alg", "RS256") != "RS256"
            or jwk.get("use", "sig") != "sig"
            or "d" in jwk
        ):
            return None
        try:
            key = jwt.PyJWK.from_dict(dict(jwk), algorithm="RS256").key
        except (jwt.PyJWTError, ValueError, TypeError):
            return None
        return (
            key
            if isinstance(key, RSAPublicKey) and key.key_size >= 2048
            else None
        )

    def _verify(
        self,
        token: str,
        flow: Authorization,
        jwks: list[dict],
    ) -> UUID:
        try:
            header = jwt.get_unverified_header(token)
            kid = header.get("kid")
            if (
                not isinstance(kid, str)
                or not 0 < len(kid) <= 128
                or header.get("alg") != "RS256"
                or header.get("typ", "JWT") != "JWT"
                or any(name in header for name in ("jku", "x5u", "crit"))
            ):
                raise OidcRejected
            matches = [key for key in jwks if key.get("kid") == kid]
            key = (
                self._verification_key(matches[0])
                if len(matches) == 1
                else None
            )
            if key is None:
                raise OidcRejected
            claims = jwt.decode(
                token,
                key,
                algorithms=["RS256"],
                issuer=self.settings.issuer,
                audience=self.settings.client_id,
                options={
                    "require": ["iss", "aud", "iat", "exp", "sub", "nonce"],
                },
            )
            audience = claims["aud"]
            if (
                claims["nonce"] != flow.nonce
                or not isinstance(claims["sub"], str)
                or not 0 < len(claims["sub"]) <= 255
                or type(claims["iat"]) is not int
                or type(claims["exp"]) is not int
                or claims.get("azp", self.settings.client_id)
                != self.settings.client_id
                or (
                    isinstance(audience, list)
                    and len(audience) > 1
                    and "azp" not in claims
                )
            ):
                raise OidcRejected
            value = claims.get(self.settings.ad_guid_claim)
            if not isinstance(value, str) or len(value) != 36:
                raise OidcRejected
            guid = UUID(value)
            if str(guid) != value.lower() or guid.int == 0:
                raise OidcRejected
            return guid
        except (jwt.PyJWTError, ValueError, TypeError) as error:
            raise OidcRejected from error

    async def exchange(self, flow: Authorization, code: str) -> UUID:
        if self._exchanges.locked():
            raise OidcUnavailable
        try:
            async with (
                self._exchanges,
                asyncio.timeout(10),
                self._client() as client,
            ):
                async with client.stream(
                    "POST",
                    self.settings.token_endpoint,
                    auth=self._client_auth,
                    data={
                        "grant_type": "authorization_code",
                        "code": code,
                        "redirect_uri": self.redirect_uri,
                        "code_verifier": flow.verifier,
                    },
                ) as response:
                    if response.status_code == 400:
                        raise OidcRejected
                    data = await self._document(response)
                token = data.get("id_token")
                if (
                    not isinstance(token, str)
                    or not 0 < len(token) <= _MAX_ID_TOKEN
                ):
                    raise OidcRejected
                return self._verify(token, flow, await self._jwks(client))
        except (httpx.HTTPError, TimeoutError, ValueError) as error:
            raise OidcUnavailable from error

    async def probe(self) -> None:
        """Check that the pinned key endpoint can supply an RS256 verifier."""
        try:
            async with asyncio.timeout(6), self._client() as client:
                keys = await self._jwks(client)
            if not any(
                isinstance(key.get("kid"), str)
                and key["kid"]
                and self._verification_key(key)
                for key in keys
            ):
                raise OidcUnavailable
        except (httpx.HTTPError, TimeoutError, ValueError) as error:
            raise OidcUnavailable from error
