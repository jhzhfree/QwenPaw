# -*- coding: utf-8 -*-
"""Authorization tests for QwenPaw Hub control-plane APIs."""

from collections.abc import AsyncIterator, Iterator, Mapping
import asyncio
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import gzip
import json
from pathlib import Path
import sqlite3
import threading
import time
from types import SimpleNamespace
from urllib.parse import urlsplit
from unittest.mock import Mock, patch
import uuid

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import ClientDisconnect
from starlette.websockets import WebSocketDisconnect
from websockets.sync.server import ServerConnection, serve

from qwenpaw.__version__ import __version__
from qwenpaw.hub.ad_auth import DirectoryIdentity, DirectoryUnavailable
from qwenpaw.hub.auth import HubAuthService, HubUser
from qwenpaw.app.routers import files
from qwenpaw.hub.config import (
    AccessSecurityConfig,
    ControlPlaneConfig,
    HubConfig,
    RateLimitConfig,
    RuntimeProxyConfig,
)
from qwenpaw.hub.control_app import create_hub_app, run_hub_app
from qwenpaw.hub.credentials import TenantCredentialVault
from qwenpaw.hub.invitations import InvitationError, InvitationService
from qwenpaw.hub.model_service.api_models import ConnectionBody
from qwenpaw.hub.model_service.gateway import ModelGateway
from qwenpaw.hub.model_service.listener import ModelListener
from qwenpaw.hub.model_service.storage import GovernanceStore
from qwenpaw.hub.provisioner import (
    RuntimeModelNetwork,
    RuntimeProvisioner,
    RuntimeProvisionerAvailability,
)
from qwenpaw.hub.models import RuntimeRecord, RuntimeState
from qwenpaw.hub.registry import RuntimeRegistry
from qwenpaw.hub.service import RuntimeService


class _FakeProvisioner(RuntimeProvisioner):
    name = "local"
    security_level = "isolated-local"

    def __init__(self, available: bool = True, port: int = 0) -> None:
        self.available = available
        self.port = port

    def preflight(self, root_dir: Path) -> RuntimeProvisionerAvailability:
        del root_dir
        return RuntimeProvisionerAvailability(
            available=self.available,
            reason=None if self.available else "sandbox unavailable",
        )

    def start(
        self,
        record: RuntimeRecord,
        credentials: Mapping[str, str],
    ) -> RuntimeRecord:
        del credentials
        return RuntimeRecord(
            **{
                **record.__dict__,
                "state": RuntimeState.RUNNING,
                "pid": 100,
                "port": self.port or record.port,
            },
        )

    def stop(self, record: RuntimeRecord) -> RuntimeRecord:
        return RuntimeRecord(
            **{
                **record.__dict__,
                "state": RuntimeState.STOPPED,
                "pid": None,
            },
        )

    def status(self, record: RuntimeRecord) -> RuntimeRecord:
        return record

    def close(self) -> None:
        return None


class _ProxyStream(httpx.AsyncByteStream):
    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b'{"product":"QwenPaw"}'


def _client(
    tmp_path: Path,
    proxy_transport: httpx.AsyncBaseTransport | None = None,
    hub_config: HubConfig | None = None,
    provisioner_available: bool = True,
    runtime_port: int = 0,
    runtime_provisioner: RuntimeProvisioner | None = None,
    client_address: tuple[str, int] = ("testclient", 50000),
    enterprise_transport: httpx.AsyncBaseTransport | None = None,
    oidc_transport: httpx.AsyncBaseTransport | None = None,
) -> TestClient:
    database = tmp_path / "control.db"
    registry = RuntimeRegistry(database)
    vault = TenantCredentialVault(
        database,
        tmp_path / "secrets" / ".vault_key",
    )

    def runtime_environment(record: RuntimeRecord) -> dict[str, str]:
        environment = vault.resolve_environment(
            tenant_id=record.tenant_id,
            runtime_id=record.runtime_id,
        )
        environment[
            "QWENPAW_RUNTIME_INTERNAL_TOKEN"
        ] = vault.get_or_create_runtime_secret(
            tenant_id=record.tenant_id,
            runtime_id=record.runtime_id,
            name="QWENPAW_RUNTIME_INTERNAL_TOKEN",
        )
        return environment

    provisioner = runtime_provisioner or _FakeProvisioner(
        provisioner_available,
        runtime_port,
    )
    service = RuntimeService(
        root_dir=tmp_path,
        registry=registry,
        provisioners={"local": provisioner},
        credential_provider=runtime_environment,
        hub_config=hub_config,
    )
    auth = HubAuthService(database, vault)
    return TestClient(
        create_hub_app(
            service,
            auth,
            proxy_transport=proxy_transport,
            hub_config=hub_config,
            enterprise_transport=enterprise_transport,
            oidc_transport=oidc_transport,
        ),
        client=client_address,
    )


def _register(client: TestClient, username: str) -> str:
    response = client.post(
        "/api/auth/register",
        json={"username": username, "password": "safe-password"},
    )
    assert response.status_code == 200
    return str(response.json()["token"])


def _ad_session(client, monkeypatch, identity: DirectoryIdentity) -> str:
    monkeypatch.setenv("QWENPAW_HUB_AD_URL", "ldaps://dc.example.test")
    with patch(
        "qwenpaw.hub.auth.ActiveDirectory.authenticate",
        return_value=identity,
    ):
        response = client.post(
            "/api/auth/login",
            json={"username": identity.upn, "password": "password"},
        )
    assert response.status_code == 200
    return str(response.json()["token"])


def _short_ad_session(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> str:
    monkeypatch.setattr("qwenpaw.hub.auth._AD_TOKEN_TTL_SECONDS", 2)
    return _ad_session(
        client,
        monkeypatch,
        DirectoryIdentity(uuid.uuid4(), "member@example.test", False),
    )


def _ad_session_with_reader(client, monkeypatch, *, interval=0.25):
    identity = DirectoryIdentity(uuid.uuid4(), "member@example.test", False)
    lookup = Mock(return_value=identity)
    monkeypatch.setenv("QWENPAW_HUB_AD_READER_UPN", "reader@example.test")
    monkeypatch.setattr(
        "qwenpaw.hub.auth._AD_SESSION_RECHECK_SECONDS",
        interval,
    )
    monkeypatch.setattr(
        "qwenpaw.hub.auth.ActiveDirectory.lookup_identity",
        lookup,
    )
    return _ad_session(client, monkeypatch, identity), lookup


def _create_user(client: TestClient, username: str) -> tuple[HubUser, str]:
    auth = client.app.state.auth_service
    user = auth.create_user(
        username=username,
        password="safe-password",
    )
    _, token = auth.authenticate(username, "safe-password")
    return user, token


@pytest.fixture(name="hub_client")
def _hub_client(tmp_path: Path) -> Iterator[TestClient]:
    with _client(tmp_path) as client:
        yield client


@pytest.fixture(name="admin_client")
def _admin_client(hub_client: TestClient) -> tuple[TestClient, str]:
    return hub_client, _register(hub_client, "owner")


def test_login_rate_limit_returns_retry_after(tmp_path: Path) -> None:
    config = HubConfig(
        control_plane=ControlPlaneConfig(
            security=AccessSecurityConfig(
                login_rate_limit=RateLimitConfig(
                    max_attempts=2,
                    window_seconds=60,
                    block_seconds=30,
                ),
            ),
        ),
    )
    with _client(tmp_path, hub_config=config) as client:
        _register(client, "owner")
        for _ in range(2):
            response = client.post(
                "/api/auth/login",
                json={"username": "owner", "password": "wrong-pass"},
            )
            assert response.status_code == 401

        blocked = client.post(
            "/api/auth/login",
            json={"username": "owner", "password": "wrong-pass"},
        )

        assert blocked.status_code == 429
        assert blocked.headers["Retry-After"] == "30"


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_websocket_proxy_requires_hub_authentication(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        with pytest.raises(WebSocketDisconnect) as caught:
            with client.websocket_connect("/api/ws/chrome"):
                pass

    assert caught.value.code == 4401


@pytest.mark.parametrize("access", ["local", "expired", "revoked"])
def test_websocket_proxy_relays_real_text_and_binary_frames(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    access: str,
) -> None:
    upstream_path = ""
    upstream_headers: dict[str, str] = {}

    def echo(connection: ServerConnection) -> None:
        nonlocal upstream_path
        upstream_path = connection.request.path
        upstream_headers.update(connection.request.headers)
        watchdog = threading.Timer(5, connection.close)
        watchdog.start()
        try:
            for message in connection:
                connection.send(message)
        finally:
            watchdog.cancel()

    with serve(echo, "127.0.0.1", 0) as server:
        port = int(server.socket.getsockname()[1])
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            with _client(tmp_path, runtime_port=port) as client:
                if access == "local":
                    token = _register(client, "owner")
                elif access == "expired":
                    token = _short_ad_session(client, monkeypatch)
                else:
                    token, lookup = _ad_session_with_reader(
                        client,
                        monkeypatch,
                    )
                with client.websocket_connect(
                    "/api/ws/echo?mode=test",
                    headers=_headers(token),
                ) as websocket:
                    websocket.send_text("hello")
                    assert websocket.receive_text() == "hello"
                    websocket.send_bytes(b"binary")
                    assert websocket.receive_bytes() == b"binary"
                    if access == "revoked":
                        lookup.return_value = None
                    if access != "local":
                        with pytest.raises(WebSocketDisconnect) as caught:
                            websocket.receive_text()
                        assert caught.value.code == 4401
                if access == "revoked":
                    assert (
                        client.get(
                            "/api/hub/me",
                            headers=_headers(token),
                        ).status_code
                        == 401
                    )
        finally:
            server.shutdown()
            thread.join(timeout=2)

    assert upstream_path == "/api/ws/echo?mode=test"
    assert upstream_headers["x-qwenpaw-runtime-token"]


def test_websocket_proxy_rejects_unavailable_runtime(tmp_path: Path) -> None:
    with _client(tmp_path, provisioner_available=False) as client:
        token = _register(client, "owner")
        with pytest.raises(WebSocketDisconnect) as caught:
            with client.websocket_connect(
                "/api/ws/chrome",
                headers=_headers(token),
            ):
                pass

    assert caught.value.code == 1013


def test_public_version_does_not_create_runtime(
    hub_client: TestClient,
) -> None:
    response = hub_client.get("/api/version")

    assert response.status_code == 200
    assert response.json() == {"version": __version__}
    assert hub_client.app.state.runtime_service.registry.list() == []


@pytest.mark.asyncio
async def test_slow_auth_status_does_not_block_event_loop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = threading.Event()
    release = threading.Event()

    with _client(tmp_path) as client:
        auth = client.app.state.auth_service

        def slow_status() -> dict[str, object]:
            started.set()
            release.wait(timeout=2)
            return {"enabled": True}

        monkeypatch.setattr(auth, "status", slow_status)
        transport = httpx.ASGITransport(app=client.app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://testserver",
        ) as async_client:
            blocked = asyncio.create_task(
                async_client.get("/api/auth/status"),
            )
            assert await asyncio.to_thread(started.wait, 1)
            responsive = await asyncio.wait_for(
                async_client.get("/api/version"),
                timeout=0.2,
            )
            release.set()
            status = await blocked

    assert responsive.status_code == 200
    assert status.json() == {"enabled": True}


def test_docker_image_management_is_admin_only(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        admin_token = _register(client, "admin")
        auth = client.app.state.auth_service
        auth.create_user(
            username="member",
            password="safe-password",
            role="user",
        )
        _, member_token = auth.authenticate("member", "safe-password")

        admin_response = client.get(
            "/api/hub/images",
            headers=_headers(admin_token),
        )
        member_response = client.get(
            "/api/hub/images",
            headers=_headers(member_token),
        )

    assert admin_response.status_code == 200
    assert admin_response.json()["available"] is False
    assert member_response.status_code == 403


def test_credential_api_rejects_runtime_control_environment(
    admin_client: tuple[TestClient, str],
) -> None:
    client, token = admin_client
    response = client.put(
        "/api/hub/credentials",
        headers=_headers(token),
        json={
            "scope": "tenant",
            "name": "PYTHONPATH",
            "value": "/",
        },
    )

    assert response.status_code == 400
    assert "reserved by the runtime" in response.json()["detail"]


def test_runtime_create_rejects_backend_overrides(
    admin_client: tuple[TestClient, str],
) -> None:
    client, token = admin_client
    top_level = client.post(
        "/api/hub/runtimes",
        json={"runtime_id": "top-level", "provisioner": "docker"},
        headers=_headers(token),
    )
    metadata = client.post(
        "/api/hub/runtimes",
        json={
            "runtime_id": "metadata",
            "metadata": {"docker": {"image": "attacker/image"}},
        },
        headers=_headers(token),
    )

    assert top_level.status_code == 422
    assert metadata.status_code == 400


def test_console_assets_use_precompression_and_immutable_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    static_dir = tmp_path / "console"
    assets_dir = static_dir / "assets"
    assets_dir.mkdir(parents=True)
    source = b"const product = 'QwenPaw';" * 100
    asset = assets_dir / "index-contenthash.js"
    small_source = b"export const ready = true;"
    small_asset = assets_dir / "small-contenthash.js"
    asset.write_bytes(source)
    small_asset.write_bytes(small_source)
    asset.with_suffix(".js.br").write_bytes(b"brotli-placeholder")
    asset.with_suffix(".js.gz").write_bytes(gzip.compress(source))
    (static_dir / "index.html").write_text(
        "<div id='root'></div>",
        encoding="utf-8",
    )
    monkeypatch.setenv("QWENPAW_CONSOLE_STATIC_DIR", str(static_dir))

    with _client(tmp_path) as client:
        compressed = client.get(
            "/assets/index-contenthash.js",
            headers={"Accept-Encoding": "br;q=0, gzip;q=1"},
        )
        identity = client.get(
            "/assets/index-contenthash.js",
            headers={"Accept-Encoding": "identity"},
        )
        small_fallback = client.get(
            "/assets/small-contenthash.js",
            headers={"Accept-Encoding": "br, gzip"},
        )

    assert compressed.status_code == 200
    assert compressed.content == source
    assert compressed.headers["content-encoding"] == "gzip"
    assert compressed.headers["vary"] == "Accept-Encoding"
    assert "immutable" in compressed.headers["cache-control"]
    assert identity.status_code == 200
    assert identity.content == source
    assert "content-encoding" not in identity.headers
    assert small_fallback.status_code == 200
    assert small_fallback.content == small_source
    assert "content-encoding" not in small_fallback.headers


def test_public_bind_requires_initialized_admin(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("QWENPAW_HUB_DIR", str(tmp_path))

    with pytest.raises(ValueError, match="initialized, enabled administrator"):
        run_hub_app(
            host="0.0.0.0",
            port=8088,
            log_level="info",
            force_public=True,
        )


@pytest.mark.parametrize("directory_managed", [False, True])
def test_public_bind_starts_with_configured_administrator_access(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    directory_managed: bool,
) -> None:
    monkeypatch.setenv("QWENPAW_HUB_DIR", str(tmp_path))
    if directory_managed:
        monkeypatch.setenv("QWENPAW_HUB_AD_URL", "ldaps://dc.example.test")
        monkeypatch.setenv("QWENPAW_HUB_AD_BASE_DN", "DC=example,DC=test")
        monkeypatch.setenv(
            "QWENPAW_HUB_AD_ADMIN_GROUP_DN",
            "CN=Hub Admins,DC=example,DC=test",
        )
    else:
        database = tmp_path / "control.db"
        vault = TenantCredentialVault(
            database,
            tmp_path / "secrets" / ".vault_key",
        )
        HubAuthService(database, vault).register("owner", "safe-password")
    config_path = tmp_path / "hub.yaml"
    config_path.write_text(
        "version: 1\ncontrol_plane:\n"
        "  public_base_url: https://qwenpaw.example.com",
        encoding="utf-8",
    )

    with (
        patch("qwenpaw.hub.control_app.create_hub_app") as create_app,
        patch("qwenpaw.hub.control_app.uvicorn.run") as uvicorn_run,
    ):
        run_hub_app(
            host="::",
            port=8088,
            log_level="info",
            config_path=config_path,
            force_public=True,
        )

    uvicorn_run.assert_called_once()
    assert uvicorn_run.call_args.kwargs["host"] == "::"
    create_app.assert_called_once()


def test_public_bind_requires_public_base_url(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("QWENPAW_HUB_DIR", str(tmp_path))
    database = tmp_path / "control.db"
    vault = TenantCredentialVault(
        database,
        tmp_path / "secrets" / ".vault_key",
    )
    HubAuthService(database, vault).register("owner", "safe-password")

    with pytest.raises(ValueError, match="public_base_url"):
        run_hub_app(
            host="0.0.0.0",
            port=8088,
            log_level="info",
            force_public=True,
        )


def test_unavailable_provisioner_keeps_control_plane_in_safe_mode(
    tmp_path: Path,
) -> None:
    with _client(tmp_path, provisioner_available=False) as client:
        anonymous_health = client.get("/api/hub/healthz")
        token = _register(client, "owner")
        health = client.get(
            "/api/hub/healthz",
            headers=_headers(token),
        )
        created = client.post(
            "/api/hub/runtimes",
            json={"runtime_id": "blocked-runtime"},
            headers=_headers(token),
        )
        proxied = client.get(
            "/api/runtime-probe",
            headers=_headers(token),
        )

        assert anonymous_health.status_code == 401
        assert health.status_code == 200
        assert health.json()["status"] == "degraded"
        assert health.json()["runtime_available"] is False
        assert health.json()["provisioner_statuses"]["local"] == {
            "available": False,
            "reason": "sandbox unavailable",
            "security_level": "isolated-local",
        }
        assert created.status_code == 503
        assert proxied.status_code == 503
        assert client.app.state.runtime_service.registry.list() == []


def test_model_network_binding_failure_keeps_hub_available(
    tmp_path: Path,
) -> None:
    with (
        patch.object(
            ModelListener,
            "check_host",
            side_effect=OSError("unbound address"),
        ),
        _client(tmp_path) as client,
    ):
        token = _register(client, "owner")
        health = client.get("/api/hub/healthz", headers=_headers(token))

        assert health.status_code == 200
        assert health.json()["runtime_available"] is False
        assert health.json()["provisioner_statuses"]["local"]["available"] is False
        assert (
            client.get("/api/runtime-probe", headers=_headers(token)).status_code
            == 503
        )


@pytest.mark.parametrize("start_fails", [False, True])
def test_health_starts_runtime_once_without_blocking_control_plane(
    tmp_path: Path,
    start_fails: bool,
) -> None:
    provisioner = _FakeProvisioner()
    entered = threading.Event()
    release = threading.Event()

    def slow_start(
        record: RuntimeRecord,
        credentials: Mapping[str, str],
    ) -> RuntimeRecord:
        del credentials
        entered.set()
        assert release.wait(timeout=3)
        if start_fails:
            raise RuntimeError("Runtime image is incompatible")
        return replace(record, state=RuntimeState.RUNNING, pid=100)

    with (
        patch.object(provisioner, "start", side_effect=slow_start) as start,
        _client(tmp_path, runtime_provisioner=provisioner) as client,
    ):
        headers = _headers(_register(client, "owner"))

        first = client.get("/api/hub/healthz", headers=headers)
        assert first.status_code == 200
        assert first.json()["runtime_state"] == "starting"
        assert entered.wait(timeout=1)

        version = client.get("/api/version")
        second = client.get("/api/hub/healthz", headers=headers)

        assert version.status_code == 200
        assert second.status_code == 200
        assert second.json()["runtime_state"] == "starting"
        assert start.call_count == 1

        release.set()
        deadline = time.monotonic() + 1
        service = client.app.state.runtime_service
        runtime_id = service.registry.list()[0].runtime_id
        while service.active_operation(runtime_id):
            if time.monotonic() >= deadline:
                pytest.fail("Runtime start operation did not finish")
            time.sleep(0.01)

        ready = client.get("/api/hub/healthz", headers=headers)
        assert ready.json()["runtime_state"] == (
            "failed" if start_fails else "running"
        )
        if start_fails:
            for _ in range(2):
                response = client.get("/api/agents", headers=headers)
                assert response.status_code == 503
                assert "image is incompatible" in response.json()["detail"]
            assert start.call_count == 1
            items = client.get(
                "/api/hub/runtimes",
                headers=headers,
            ).json()["items"]
            assert items[0]["state"] == "failed"
            assert items[0]["endpoint"] == ""

        event_loop_threads: list[int] = []
        registry_read_threads: list[int] = []
        runtime_available = service.runtime_available
        get_runtime = service.get

        def track_event_loop() -> bool:
            event_loop_threads.append(threading.get_ident())
            return runtime_available()

        def track_registry_read(runtime_id: str) -> RuntimeRecord:
            registry_read_threads.append(threading.get_ident())
            return get_runtime(runtime_id)

        with (
            patch.object(service, "runtime_available", track_event_loop),
            patch.object(service, "get", track_registry_read),
        ):
            checked = client.get("/api/hub/healthz", headers=headers)

        assert checked.status_code == 200
        assert registry_read_threads
        assert event_loop_threads[0] not in registry_read_threads


def test_runtime_ownership_and_admin_user_management(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        admin_token = _register(client, "owner")
        current_settings = client.get(
            "/api/hub/admin/settings",
            headers=_headers(admin_token),
        )
        payload = current_settings.json()
        payload["config"]["control_plane"]["registration"]["mode"] = "open"
        settings = client.put(
            "/api/hub/admin/settings",
            json={
                "revision": payload["revision"],
                "config": payload["config"],
            },
            headers=_headers(admin_token),
        )
        assert settings.status_code == 200
        assert settings.json()["revision"] == payload["revision"] + 1
        user_token = _register(client, "member")

        created = client.post(
            "/api/hub/runtimes",
            json={"runtime_id": "admin-runtime"},
            headers=_headers(admin_token),
        )
        assert created.status_code == 201

        forbidden = client.get(
            "/api/hub/runtimes/admin-runtime",
            headers=_headers(user_token),
        )
        assert forbidden.status_code == 404

        own = client.post(
            "/api/hub/runtimes",
            json={"runtime_id": "member-runtime"},
            headers=_headers(user_token),
        )
        assert own.status_code == 201
        user_list = client.get(
            "/api/hub/runtimes",
            headers=_headers(user_token),
        )
        assert [item["runtime_id"] for item in user_list.json()["items"]] == [
            "member-runtime",
        ]
        admin_list = client.get(
            "/api/hub/runtimes",
            headers=_headers(admin_token),
        )
        assert {item["runtime_id"] for item in admin_list.json()["items"]} == {
            "admin-runtime",
            "member-runtime",
        }

        denied_users = client.get(
            "/api/hub/admin/users",
            headers=_headers(user_token),
        )
        assert denied_users.status_code == 403

        current = client.get(
            "/api/hub/me",
            headers=_headers(admin_token),
        )
        user_id = current.json()["user_id"]
        demoted = client.patch(
            f"/api/hub/admin/users/{user_id}",
            json={"role": "user"},
            headers=_headers(admin_token),
        )
        assert demoted.status_code == 409
        assert current.json()["profile"]["workspace_dir"] == "/workspace"
        updated = client.patch(
            f"/api/hub/admin/users/{user_id}",
            json={"profile": {"workspace_dir": "/data/owner"}},
            headers=_headers(admin_token),
        )
        assert updated.status_code == 200
        assert updated.json()["profile"]["workspace_dir"] == "/data/owner"


def test_settings_apply_immediately_and_reject_stale_revision(
    tmp_path: Path,
) -> None:
    with _client(tmp_path) as client:
        admin_token = _register(client, "owner")
        current = client.get(
            "/api/hub/admin/settings",
            headers=_headers(admin_token),
        )
        assert current.status_code == 200
        payload = current.json()
        payload["config"]["capacity"] = {
            "max_running_runtimes": 0,
        }

        updated = client.put(
            "/api/hub/admin/settings",
            json={
                "revision": payload["revision"],
                "config": payload["config"],
            },
            headers=_headers(admin_token),
        )
        blocked = client.post(
            "/api/hub/runtimes",
            json={"runtime_id": "over-quota", "auto_start": True},
            headers=_headers(admin_token),
        )
        stale = client.put(
            "/api/hub/admin/settings",
            json={
                "revision": payload["revision"],
                "config": payload["config"],
            },
            headers=_headers(admin_token),
        )

        assert updated.status_code == 200
        assert updated.json()["revision"] == payload["revision"] + 1
        assert blocked.status_code == 409
        assert "runtime limit reached" in blocked.json()["detail"]
        assert stale.status_code == 409
        assert "changed concurrently" in stale.json()["detail"]


def test_settings_return_422_for_non_finite_proxy_timeout(
    admin_client: tuple[TestClient, str],
) -> None:
    """Hub validation errors use the shared JSON-safe response handler."""
    client, admin_token = admin_client
    current = client.get(
        "/api/hub/admin/settings",
        headers=_headers(admin_token),
    )
    payload = current.json()
    payload["config"]["control_plane"]["proxy"][
        "request_idle_timeout_seconds"
    ] = float("nan")

    response = client.put(
        "/api/hub/admin/settings",
        content=json.dumps(
            {
                "revision": payload["revision"],
                "config": payload["config"],
            },
        ),
        headers={
            **_headers(admin_token),
            "content-type": "application/json",
        },
    )

    assert response.status_code == 422
    error = response.json()["detail"][0]
    assert error["loc"] == [
        "body",
        "config",
        "control_plane",
        "proxy",
        "request_idle_timeout_seconds",
    ]
    assert error["input"] == "NaN"


def test_credential_api_never_returns_plaintext(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        token = _register(client, "owner")
        response = client.put(
            "/api/hub/credentials",
            json={
                "scope": "tenant",
                "name": "OPENAI_API_KEY",
                "value": "private-value",
            },
            headers=_headers(token),
        )
        assert response.status_code == 204

        listed = client.get(
            "/api/hub/credentials",
            headers=_headers(token),
        )
        assert listed.status_code == 200
        assert listed.json()["items"][0]["name"] == "OPENAI_API_KEY"
        assert "private-value" not in listed.text


def test_standard_api_proxies_to_personal_runtime(tmp_path: Path) -> None:
    async def proxy_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/runtime-probe"
        assert request.headers["X-QwenPaw-Runtime-Token"]
        assert "authorization" not in request.headers
        return httpx.Response(
            200,
            stream=_ProxyStream(),
            headers={"Content-Type": "application/json"},
        )

    transport = httpx.MockTransport(proxy_handler)
    with _client(tmp_path, transport) as client:
        token = _register(client, "owner")
        response = client.get(
            "/api/runtime-probe",
            headers=_headers(token),
        )

        assert response.status_code == 200
        assert response.json() == {"product": "QwenPaw"}
        runtimes = client.get(
            "/api/hub/runtimes",
            headers=_headers(token),
        ).json()
        assert runtimes["total"] == 1
        assert runtimes["items"][0]["state"] == "running"
        assert runtimes["items"][0]["owner_user_id"]
        assert runtimes["items"][0]["metadata"]["hub_default"] is True


@pytest.mark.parametrize("path", ["runtime-probe", "models"])
def test_personal_api_without_model_capability(
    tmp_path: Path,
    path: str,
) -> None:
    """An already-running runtime needs no model token for personal APIs."""
    calls = []

    async def proxy_handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(200, stream=_ProxyStream())

    with _client(tmp_path, httpx.MockTransport(proxy_handler)) as client:
        token = _register(client, "owner")
        assert (
            client.get(
                "/api/runtime-probe",
                headers=_headers(token),
            ).status_code
            == 200
        )
        store = client.app.state.model_catalog.store
        with store.connect() as db:
            db.execute("DELETE FROM hub_model_runtime_tokens")
        response = client.get(f"/api/{path}", headers=_headers(token))

        assert response.status_code == 200
        assert calls == ["/api/runtime-probe", f"/api/{path}"]
        with store.connect() as db:
            assert (
                db.execute(
                    "SELECT COUNT(*) FROM hub_model_runtime_tokens",
                ).fetchone()[0]
                == 0
            )


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "catalog"),
        ("POST", "v1/chat/completions"),
    ],
)
def test_model_routes_only_exist_on_model_listener(
    tmp_path: Path,
    method: str,
    path: str,
) -> None:
    """Model capabilities cannot reach control routes or bypass isolation."""
    calls = []

    async def proxy_handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(200, stream=_ProxyStream())

    with _client(tmp_path, httpx.MockTransport(proxy_handler)) as client:
        token = _register(client, "owner")
        client.get("/api/runtime-probe", headers=_headers(token))
        state = client.app.state
        record = state.runtime_service.registry.list()[0]
        capability = state.model_catalog.issue_token(record)
        calls.clear()
        url = f"/api/hub/model-runtime/{path}"
        for credential in (token, capability):
            response = client.request(
                method,
                url,
                headers=_headers(credential),
                json={},
            )
            assert response.status_code in (401, 404)
        assert not calls

        with TestClient(state.model_listener.app) as model_client:
            for credential in ("", token):
                response = model_client.request(
                    method,
                    url,
                    headers=_headers(credential),
                    json={},
                )
                assert response.status_code == 401
            response = model_client.request(
                method,
                url,
                headers=_headers(capability),
                json={},
            )
            assert response.status_code == (200 if method == "GET" else 422)
            for control_path in ("admin/model-policy", "me/models"):
                assert (
                    model_client.get(
                        f"/api/hub/{control_path}",
                        headers=_headers(capability),
                    ).status_code
                    == 404
                )


def test_model_network_snapshot_is_reused_for_credentials(
    tmp_path: Path,
) -> None:
    """Binding and runtime injection share one provisioner discovery."""
    provisioner = _FakeProvisioner()
    network = RuntimeModelNetwork("127.0.0.1", "runtime-host.example")

    async def proxy_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=_ProxyStream())

    with (
        patch.object(
            provisioner,
            "model_network",
            return_value=network,
        ) as discover,
        patch.object(provisioner, "start", wraps=provisioner.start) as start,
        _client(
            tmp_path,
            httpx.MockTransport(proxy_handler),
            runtime_provisioner=provisioner,
        ) as client,
    ):
        token = _register(client, "owner")
        assert (
            client.get(
                "/api/runtime-probe",
                headers=_headers(token),
            ).status_code
            == 200
        )
        discover.assert_called_once_with()
        credentials = start.call_args.args[1]
        assert credentials["QWENPAW_HUB_MODEL_URL"] == network.url(
            client.app.state.model_listener.port,
        )


def test_admin_model_test_keeps_shared_gateway(
    admin_client: tuple[TestClient, str],
) -> None:
    """Listener separation preserves administrator model test requests."""
    client, token = admin_client
    with patch.object(
        client.app.state.model_gateway,
        "call",
        return_value={"ok": True},
    ) as call:
        response = client.post(
            "/api/hub/admin/models/model-a/test",
            headers=_headers(token),
        )
    assert response.status_code == 200
    call.assert_awaited_once()
    identity, body = call.call_args.args
    assert identity["runtime_id"] == "admin-test"
    assert body["model"] == "model-a"


def test_model_startup_io_runs_outside_event_loop(tmp_path: Path) -> None:
    """Recovery and listener binding must not block the Hub event loop."""
    checked = []
    recover = ModelGateway.recover
    bind = ModelListener._bind  # pylint: disable=protected-access
    discover = _FakeProvisioner.model_network

    def assert_worker(name: str) -> None:
        with pytest.raises(RuntimeError, match="no running event loop"):
            asyncio.get_running_loop()
        checked.append(name)

    def recover_off_loop(gateway: ModelGateway) -> None:
        assert_worker("recover")
        recover(gateway)

    def bind_off_loop(listener: ModelListener, hosts):
        assert_worker("bind")
        return bind(listener, hosts)

    def discover_off_loop(provisioner: _FakeProvisioner):
        assert_worker("discover")
        return discover(provisioner)

    with (
        patch.object(ModelGateway, "recover", recover_off_loop),
        patch.object(ModelListener, "_bind", bind_off_loop),
        patch.object(_FakeProvisioner, "model_network", discover_off_loop),
        _client(tmp_path),
    ):
        assert checked == ["recover", "discover", "bind"]


def test_model_secret_cleanup_log_is_redacted(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A cleanup failure cannot leak keys or vault references via errors."""
    with _client(tmp_path) as client:
        catalog = client.app.state.model_catalog
        body = ConnectionBody(
            name="Provider",
            base_url="https://example.com/v1",
            api_key="test-sensitive-key",
            quota_scope="provider",
        )
        with (
            patch.object(
                catalog,
                "_validate_default",
                side_effect=ValueError("invalid default"),
            ),
            patch.object(
                catalog.vault,
                "delete",
                side_effect=RuntimeError("MODEL_reference test-sensitive-key"),
            ),
            pytest.raises(ValueError, match="invalid default"),
        ):
            catalog.save_connection(body)
        assert "Could not remove unused model secret" in caplog.text
        assert "MODEL_" not in caplog.text
        assert body.api_key not in caplog.text


def test_runtime_create_rejects_endpoint_overrides(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        token = _register(client, "owner")
        response = client.post(
            "/api/hub/runtimes",
            json={
                "runtime_id": "external-runtime",
                "host": "192.0.2.10",
                "port": 8088,
            },
            headers=_headers(token),
        )

    assert response.status_code == 422


def test_proxy_rejects_non_loopback_runtime_record(tmp_path: Path) -> None:
    calls = 0

    async def proxy_handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        del request
        calls += 1
        return httpx.Response(200, stream=_ProxyStream())

    transport = httpx.MockTransport(proxy_handler)
    with _client(tmp_path, transport) as client:
        token = _register(client, "owner")
        headers = _headers(token)
        assert client.get("/api/probe", headers=headers).status_code == 200
        service = client.app.state.runtime_service
        record = service.registry.list()[0]
        service.registry.save(replace(record, host="192.0.2.10"))

        response = client.get("/api/probe", headers=headers)

    assert response.status_code == 503
    assert "loopback-only" in response.json()["detail"]
    assert calls == 1


def test_proxy_rejects_declared_request_body_over_limit(
    tmp_path: Path,
) -> None:
    called = False

    async def proxy_handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        del request
        called = True
        return httpx.Response(200, stream=_ProxyStream())

    config = HubConfig(
        control_plane=ControlPlaneConfig(
            proxy=RuntimeProxyConfig(max_request_size_mb=1),
        ),
    )
    transport = httpx.MockTransport(proxy_handler)
    with _client(tmp_path, transport, hub_config=config) as client:
        token = _register(client, "owner")
        response = client.post(
            "/api/runtime-probe",
            content=b"x" * (1024 * 1024 + 1),
            headers=_headers(token),
        )

    assert response.status_code == 413
    assert called is False


def test_proxy_times_out_waiting_for_response_headers(
    tmp_path: Path,
) -> None:
    async def proxy_handler(request: httpx.Request) -> httpx.Response:
        await request.aread()
        await asyncio.sleep(0.05)
        return httpx.Response(200, stream=_ProxyStream())

    config = HubConfig(
        control_plane=ControlPlaneConfig(
            proxy=RuntimeProxyConfig(
                response_header_timeout_seconds=0.01,
            ),
        ),
    )
    transport = httpx.MockTransport(proxy_handler)
    with _client(tmp_path, transport, hub_config=config) as client:
        token = _register(client, "owner")
        response = client.post(
            "/api/runtime-probe",
            content=b"request",
            headers=_headers(token),
        )

    assert response.status_code == 504


def test_proxy_does_not_time_out_stream_after_response_headers(
    tmp_path: Path,
) -> None:
    class _SlowResponseStream(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            await asyncio.sleep(0.05)
            yield b"event: complete\n\n"

    async def proxy_handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(
            200,
            stream=_SlowResponseStream(),
            headers={"Content-Type": "text/event-stream"},
        )

    config = HubConfig(
        control_plane=ControlPlaneConfig(
            proxy=RuntimeProxyConfig(
                response_header_timeout_seconds=0.01,
            ),
        ),
    )
    transport = httpx.MockTransport(proxy_handler)
    with _client(tmp_path, transport, hub_config=config) as client:
        token = _register(client, "owner")
        response = client.get(
            "/api/runtime-events",
            headers=_headers(token),
        )

    assert response.status_code == 200
    assert response.text == "event: complete\n\n"


@pytest.mark.parametrize("wait_for_headers", [False, True])
def test_proxy_stops_ad_requests_at_session_expiry(
    tmp_path,
    monkeypatch,
    wait_for_headers,
):
    closed = False

    class _DirectoryResponseStream(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b"event: started\n\n"
            await asyncio.sleep(3)
            yield b"event: too-late\n\n"

        async def aclose(self) -> None:
            nonlocal closed
            closed = True

    async def proxy_handler(request: httpx.Request) -> httpx.Response:
        await request.aread()
        if wait_for_headers:
            await asyncio.sleep(3)
        return httpx.Response(
            200,
            stream=_DirectoryResponseStream(),
            headers={"Content-Type": "text/event-stream"},
        )

    transport = httpx.MockTransport(proxy_handler)
    with _client(tmp_path, transport) as client:
        token = _short_ad_session(client, monkeypatch)
        response = client.get("/api/runtime-events", headers=_headers(token))

    if wait_for_headers:
        assert response.status_code == 401
    else:
        assert response.status_code == 200
        assert response.text == "event: started\n\n"
        assert closed


def test_directory_revocation_ends_open_event_stream(tmp_path, monkeypatch):
    class _Events(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b"event: started\n\n"
            lookup.return_value = None
            await asyncio.sleep(2)
            yield b"event: after-revocation\n\n"

    async def proxy_handler(request: httpx.Request) -> httpx.Response:
        await request.aread()
        return httpx.Response(
            200,
            stream=_Events(),
            headers={"Content-Type": "text/event-stream"},
        )

    with _client(tmp_path, httpx.MockTransport(proxy_handler)) as client:
        token, lookup = _ad_session_with_reader(client, monkeypatch)
        response = client.get("/api/runtime-events", headers=_headers(token))
        denied = client.get("/api/hub/me", headers=_headers(token))

    assert response.status_code == 200
    assert response.content == b"event: started\n\n"
    assert denied.status_code == 401


def test_directory_reader_outage_denies_access_without_revoking_session(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr("qwenpaw.hub.auth._AD_SESSION_RETRY_SECONDS", 0)
    with _client(tmp_path) as client:
        token, lookup = _ad_session_with_reader(
            client,
            monkeypatch,
            interval=0,
        )
        lookup.side_effect = DirectoryUnavailable("private endpoint details")
        unavailable = client.get("/api/auth/verify", headers=_headers(token))
        lookup.side_effect = None
        recovered = client.get("/api/auth/verify", headers=_headers(token))

    assert unavailable.status_code == 503
    assert unavailable.json() == {"detail": "Active Directory is unavailable."}
    assert unavailable.headers["Retry-After"] == "2"
    assert recovered.status_code == 200


def test_deleted_personal_runtime_is_recreated_on_next_proxy(
    tmp_path: Path,
) -> None:
    async def proxy_handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(200, stream=_ProxyStream())

    transport = httpx.MockTransport(proxy_handler)
    with _client(tmp_path, transport) as client:
        admin_token = _register(client, "owner")
        member, member_token = _create_user(client, "member")
        member_headers = _headers(member_token)
        assert (
            client.get("/api/probe", headers=member_headers).status_code == 200
        )
        runtime_id = f"personal-{member.user_id[:24]}"
        original = client.app.state.runtime_service.get(runtime_id)
        marker = original.working_dir / "retained.txt"
        marker.write_text("retained", encoding="utf-8")

        stopped = client.post(
            f"/api/hub/runtimes/{runtime_id}/stop",
            headers=_headers(admin_token),
        )
        deleted = client.delete(
            f"/api/hub/runtimes/{runtime_id}",
            headers=_headers(admin_token),
        )
        recreated_response = client.get("/api/probe", headers=member_headers)
        recreated = client.app.state.runtime_service.get(runtime_id)

        assert stopped.status_code == 200
        assert deleted.status_code == 204
        assert recreated_response.status_code == 200
        assert recreated.runtime_id == runtime_id
        assert recreated.owner_user_id == member.user_id
        assert recreated.state is RuntimeState.RUNNING
        assert marker.read_text(encoding="utf-8") == "retained"


def test_proxy_closes_upstream_client_when_request_disconnects(
    tmp_path: Path,
) -> None:
    class _DisconnectingClient:
        closed = False

        def build_request(self, *_: object, **__: object) -> object:
            return object()

        async def send(self, *_: object, **__: object) -> None:
            raise ClientDisconnect()

        async def aclose(self) -> None:
            self.closed = True

    upstream_client = _DisconnectingClient()
    with _client(tmp_path) as client:
        token = _register(client, "owner")
        with patch(
            "qwenpaw.hub.control_app.httpx.AsyncClient",
            return_value=upstream_client,
        ):
            response = client.post(
                "/api/runtime-probe",
                content=b"partial request",
                headers=_headers(token),
            )

    assert response.status_code == 499
    assert response.content == b""
    assert upstream_client.closed is True


def test_authenticated_user_changes_only_their_password(
    tmp_path: Path,
) -> None:
    with _client(tmp_path) as client:
        old_token = _register(client, "owner")

        changed = client.post(
            "/api/hub/me/password",
            json={"new_password": "new-safe-password"},
            headers=_headers(old_token),
        )

        assert changed.status_code == 200
        assert changed.json()["username"] == "owner"
        assert "token" not in changed.json()
        assert (
            client.get(
                "/api/hub/me",
                headers=_headers(old_token),
            ).status_code
            == 401
        )
        login = client.post(
            "/api/auth/login",
            json={
                "username": "owner",
                "password": "new-safe-password",
            },
        )
        assert login.status_code == 200
        new_token = login.json()["token"]
        assert (
            client.get(
                "/api/hub/me",
                headers=_headers(new_token),
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/auth/login",
                json={"username": "owner", "password": "safe-password"},
            ).status_code
            == 401
        )
        assert (
            client.post(
                "/api/auth/login",
                json={
                    "username": "owner",
                    "password": "new-safe-password",
                },
            ).status_code
            == 200
        )


def test_authenticated_user_restarts_only_their_personal_runtime(
    tmp_path: Path,
) -> None:
    async def proxy_handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(200, stream=_ProxyStream())

    with _client(tmp_path, httpx.MockTransport(proxy_handler)) as client:
        admin_token = _register(client, "owner")
        member, member_token = _create_user(client, "member")
        client.get("/api/probe", headers=_headers(admin_token))
        client.get("/api/probe", headers=_headers(member_token))

        restarted = client.post(
            "/api/hub/me/runtime/restart",
            headers=_headers(member_token),
        )
        audit = client.get(
            "/api/hub/admin/audit?action=runtime.restart",
            headers=_headers(admin_token),
        )

        assert restarted.status_code == 200
        assert restarted.json()["owner_user_id"] == member.user_id
        assert restarted.json()["runtime_id"].startswith(
            f"personal-{member.user_id[:24]}",
        )
        assert audit.status_code == 200
        assert audit.json()["total"] == 1
        assert audit.json()["items"][0]["actor_user_id"] == member.user_id


def test_admin_stop_and_disable_have_distinct_owner_recovery(
    tmp_path: Path,
) -> None:
    async def proxy_handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(200, stream=_ProxyStream())

    with _client(tmp_path, httpx.MockTransport(proxy_handler)) as client:
        admin_token = _register(client, "owner")
        member, member_token = _create_user(client, "member")
        member_headers = _headers(member_token)
        assert (
            client.get("/api/probe", headers=member_headers).status_code == 200
        )
        runtime_id = f"personal-{member.user_id[:24]}"

        stopped = client.post(
            f"/api/hub/runtimes/{runtime_id}/stop",
            headers=_headers(admin_token),
        )
        health = client.get("/api/hub/healthz", headers=member_headers)
        blocked_proxy = client.get("/api/probe", headers=member_headers)

        assert stopped.status_code == 200
        assert stopped.json()["desired_state"] == "stopped"
        assert stopped.json()["start_policy"] == "owner_allowed"
        assert health.json()["runtime_desired_state"] == "stopped"
        assert health.json()["runtime_start_policy"] == "owner_allowed"
        assert blocked_proxy.status_code == 423
        assert (
            client.app.state.runtime_service.get(
                runtime_id,
            ).state
            is RuntimeState.STOPPED
        )

        restarted = client.post(
            "/api/hub/me/runtime/restart",
            headers=member_headers,
        )
        assert restarted.status_code == 200
        assert restarted.json()["state"] == "running"

        disabled = client.post(
            f"/api/hub/runtimes/{runtime_id}/disable",
            headers=_headers(admin_token),
        )
        denied_delete = client.delete(
            f"/api/hub/runtimes/{runtime_id}",
            headers=member_headers,
        )
        retained = client.get(
            f"/api/hub/runtimes/{runtime_id}",
            headers=member_headers,
        )
        denied_restart = client.post(
            "/api/hub/me/runtime/restart",
            headers=member_headers,
        )
        denied_start = client.post(
            f"/api/hub/runtimes/{runtime_id}/start",
            headers=member_headers,
        )

        assert disabled.status_code == 200
        assert disabled.json()["start_policy"] == "admin_only"
        assert denied_delete.status_code == 403
        assert retained.status_code == 200
        assert retained.json()["start_policy"] == "admin_only"
        assert denied_restart.status_code == 423
        assert denied_start.status_code == 403

        enabled = client.post(
            f"/api/hub/runtimes/{runtime_id}/start",
            headers=_headers(admin_token),
        )
        assert enabled.status_code == 200
        assert enabled.json()["start_policy"] == "owner_allowed"
        assert (
            client.get("/api/probe", headers=member_headers).status_code == 200
        )
        assert (
            client.post(
                f"/api/hub/runtimes/{runtime_id}/stop",
                headers=_headers(admin_token),
            ).status_code
            == 200
        )
        assert (
            client.delete(
                f"/api/hub/runtimes/{runtime_id}",
                headers=_headers(admin_token),
            ).status_code
            == 204
        )


def test_hub_lists_use_server_side_pagination_and_filters(
    tmp_path: Path,
) -> None:
    with _client(tmp_path) as client:
        token = _register(client, "owner")
        auth = client.app.state.auth_service
        for index in range(4):
            runtime_token = token
            if index:
                username = f"member-{index}"
                auth.create_user(
                    username=username,
                    password="safe-password",
                )
                _, runtime_token = auth.authenticate(
                    username,
                    "safe-password",
                )
            created = client.post(
                "/api/hub/runtimes",
                json={"runtime_id": f"runtime-{index}"},
                headers=_headers(runtime_token),
            )
            assert created.status_code == 201
        client.post(
            "/api/hub/runtimes/runtime-3/start",
            headers=_headers(token),
        )

        page = client.get(
            "/api/hub/runtimes?page=2&page_size=2",
            headers=_headers(token),
        )
        filtered = client.get(
            "/api/hub/runtimes?q=runtime-3&state=running",
            headers=_headers(token),
        )

        assert page.status_code == 200
        assert page.json()["total"] == 4
        assert page.json()["pages"] == 2
        assert len(page.json()["items"]) == 2
        assert filtered.json()["total"] == 1
        assert filtered.json()["items"][0]["runtime_id"] == "runtime-3"
        assert filtered.json()["items"][0]["owner_username"] == "member-3"
        assert filtered.json()["items"][0]["owner_role"] == "user"

        username_search = client.get(
            "/api/hub/runtimes?q=owner",
            headers=_headers(token),
        )
        username_filter = client.get(
            "/api/hub/runtimes?owner=owner",
            headers=_headers(token),
        )
        exact_owner = client.get(
            "/api/hub/runtimes",
            params={"owner_id": filtered.json()["items"][0]["owner_user_id"]},
            headers=_headers(token),
        )

        assert username_search.status_code == 200
        assert username_search.json()["total"] == 1
        assert username_filter.status_code == 200
        assert username_filter.json()["total"] == 1
        assert exact_owner.status_code == 200
        assert [
            item["runtime_id"] for item in exact_owner.json()["items"]
        ] == [
            "runtime-3",
        ]


def test_deleted_runtime_owner_returns_no_username(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        admin_token = _register(client, "owner")
        auth = client.app.state.auth_service
        member, member_token = _create_user(client, "former-member")
        created = client.post(
            "/api/hub/runtimes",
            json={"runtime_id": "orphaned-runtime"},
            headers=_headers(member_token),
        )
        with closing(sqlite3.connect(auth.database_path)) as connection:
            with connection:
                connection.execute(
                    "UPDATE hub_users SET deleted_at = ? WHERE user_id = ?",
                    ("2026-01-01T00:00:00Z", member.user_id),
                )
        runtimes = client.get(
            "/api/hub/runtimes?q=orphaned-runtime",
            headers=_headers(admin_token),
        )

    assert created.status_code == 201
    assert created.json()["owner_username"] == "former-member"
    assert runtimes.status_code == 200
    assert runtimes.json()["items"][0]["owner_username"] is None
    assert runtimes.json()["items"][0]["owner_role"] is None


def test_operations_overview_and_audit_are_real_and_sanitized(
    tmp_path: Path,
) -> None:
    with _client(tmp_path) as client:
        token = _register(client, "owner")
        stored = client.put(
            "/api/hub/credentials",
            json={
                "scope": "tenant",
                "name": "OPENAI_API_KEY",
                "value": "must-never-be-audited",
            },
            headers=_headers(token),
        )
        created = client.post(
            "/api/hub/runtimes",
            json={"runtime_id": "audited-runtime"},
            headers=_headers(token),
        )

        overview = client.get(
            "/api/hub/admin/overview",
            headers=_headers(token),
        )
        audit = client.get(
            "/api/hub/admin/audit?page_size=10",
            headers=_headers(token),
        )

        assert stored.status_code == 204
        assert created.status_code == 201
        assert overview.status_code == 200
        assert overview.json()["total_runtimes"] == 1
        assert overview.json()["runtime_counts"]["created"] == 1
        assert overview.json()["total_users"] == 1
        assert set(overview.json()["host"]) == {
            "cpu_percent",
            "memory_percent",
            "disk_percent",
            "memory_used",
            "memory_total",
            "memory_available",
            "disk_used",
            "disk_total",
            "disk_free",
            "disk_path",
        }
        assert audit.status_code == 200
        assert audit.json()["total"] == 3
        assert "must-never-be-audited" not in audit.text
        assert {event["action"] for event in audit.json()["items"]} == {
            "auth.register",
            "credential.store",
            "runtime.create",
        }


def test_login_attempts_are_audited_with_outcome_and_source(
    tmp_path: Path,
) -> None:
    """Granted and rejected logins must both reach the audit log."""
    with _client(tmp_path) as client:
        token = _register(client, "owner")
        granted = client.post(
            "/api/auth/login",
            json={"username": "owner", "password": "safe-password"},
        )
        rejected = client.post(
            "/api/auth/login",
            json={"username": "owner", "password": "wrong-password"},
        )

        audit = client.get(
            "/api/hub/admin/audit?action=auth.login&page_size=10",
            headers=_headers(token),
        )
        events = audit.json()["items"]

        assert granted.status_code == 200
        assert rejected.status_code == 401
        assert audit.json()["total"] == 2
        assert {event["outcome"] for event in events} == {
            "failure",
            "success",
        }
        failure = next(
            event for event in events if event["outcome"] == "failure"
        )
        success = next(
            event for event in events if event["outcome"] == "success"
        )
        assert failure["actor_username"] == "owner"
        assert failure["remote_address"]
        assert failure["detail"]["reason"]
        assert success["actor_user_id"]
        assert "wrong-password" not in audit.text


def test_rejected_registration_is_audited(tmp_path: Path) -> None:
    """A denied registration attempt must leave an audit trail."""
    with _client(tmp_path) as client:
        token = _register(client, "owner")
        duplicate = client.post(
            "/api/auth/register",
            json={"username": "owner", "password": "safe-password"},
        )

        audit = client.get(
            "/api/hub/admin/audit?action=auth.register",
            headers=_headers(token),
        )
        events = audit.json()["items"]

        assert duplicate.status_code in (403, 409)
        assert audit.json()["total"] == 2
        denied = next(
            event for event in events if event["outcome"] == "failure"
        )
        assert denied["actor_username"] == "owner"
        assert denied["detail"]["reason"]


def test_invitation_failures_map_to_distinct_statuses(
    tmp_path: Path,
) -> None:
    """Each invitation rejection reason keeps its own HTTP semantics."""
    config = HubConfig(
        control_plane=ControlPlaneConfig(
            security=AccessSecurityConfig(
                registration_rate_limit=RateLimitConfig(
                    max_attempts=100,
                    window_seconds=3600,
                    block_seconds=3600,
                ),
            ),
        ),
    )
    with _client(tmp_path, hub_config=config) as client:
        admin_token = _register(client, "owner")
        database = tmp_path / "control.db"
        with closing(sqlite3.connect(database)) as connection:
            with connection:
                connection.execute(
                    "UPDATE hub_settings SET value_json = ? WHERE key = ?",
                    ('"invite"', "registration_mode"),
                )
        invitations = InvitationService(
            GovernanceStore(database),
            client.app.state.auth_service,
        )

        def issue(**overrides) -> dict:
            values = {
                "valid_days": 7,
                "request_id": uuid.uuid4().hex,
                "model_ids": [],
                "count": 1,
                "note": "support batch",
                "token_limit": None,
                "inherit_budget": True,
            }
            values.update(overrides)
            return invitations.create(
                "owner",
                SimpleNamespace(**values),
            )

        def attempt(username: str, code: str):
            return client.post(
                "/api/auth/register",
                json={
                    "username": username,
                    "password": "safe-password",
                    "invite_code": code,
                },
            )

        missing = attempt("u-missing", "forged-code")
        assert missing.status_code == 404
        assert missing.json()["detail"] == ("Invitation code not found")

        revoked_batch = issue()
        invitations.revoke(revoked_batch["id"])
        revoked = attempt(
            "u-revoked",
            revoked_batch["codes"][0]["code"],
        )
        assert revoked.status_code == 410
        assert revoked.json()["detail"] == "Invitation revoked"

        used_code = issue()["codes"][0]["code"]
        assert attempt("u-first", used_code).status_code == 200
        replay = attempt("u-replay", used_code)
        assert replay.status_code == 409
        assert replay.json()["detail"] == "Invitation already used"

        expired_batch = issue()
        past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        with closing(sqlite3.connect(database)) as connection:
            with connection:
                connection.execute(
                    "UPDATE hub_invites SET expires_at = ? WHERE id = ?",
                    (past, expired_batch["codes"][0]["id"]),
                )
        expired = attempt(
            "u-expired",
            expired_batch["codes"][0]["code"],
        )
        assert expired.status_code == 410
        assert expired.json()["detail"] == "Invitation expired"

        # The endpoint short-circuits non-invite modes, so the
        # registration_closed branch is only reachable through a
        # mode flip racing the request; force it deterministically.
        race_batch = issue()
        with patch.object(
            InvitationService,
            "redeem",
            side_effect=InvitationError("registration_closed"),
        ):
            race = attempt(
                "u-race",
                race_batch["codes"][0]["code"],
            )
        assert race.status_code == 403
        assert race.json()["detail"] == ("Invitation registration disabled")

        audit = client.get(
            "/api/hub/admin/audit?action=auth.register",
            headers=_headers(admin_token),
        )
        reasons = [
            event["detail"]["reason"]
            for event in audit.json()["items"]
            if event["outcome"] == "failure"
        ]
        assert set(reasons) == {
            "invitation.not_found",
            "invitation.revoked",
            "invitation.already_used",
            "invitation.expired",
            "invitation.registration_closed",
        }


def test_failed_runtime_creation_is_audited(tmp_path: Path) -> None:
    """A rejected runtime creation must be audited, not silently lost."""
    with _client(tmp_path, provisioner_available=False) as client:
        token = _register(client, "owner")
        created = client.post(
            "/api/hub/runtimes",
            json={"runtime_id": "blocked-runtime"},
            headers=_headers(token),
        )

        audit = client.get(
            "/api/hub/admin/audit?action=runtime.create",
            headers=_headers(token),
        )
        events = audit.json()["items"]

        assert created.status_code == 503
        assert audit.json()["total"] == 1
        assert events[0]["outcome"] == "failure"
        assert events[0]["resource_id"] == "blocked-runtime"
        assert "sandbox unavailable" in events[0]["detail"]["reason"]


def test_reserved_metadata_rejection_is_audited(tmp_path: Path) -> None:
    """A denied backend override must be audited like other denials."""
    with _client(tmp_path) as client:
        token = _register(client, "owner")
        rejected = client.post(
            "/api/hub/runtimes",
            json={
                "runtime_id": "blocked",
                "metadata": {"docker": {"image": "attacker/image"}},
            },
            headers=_headers(token),
        )

        audit = client.get(
            "/api/hub/admin/audit?action=runtime.create&outcome=failure",
            headers=_headers(token),
        )
        events = audit.json()["items"]

        assert rejected.status_code == 400
        assert audit.json()["total"] == 1
        assert events[0]["resource_id"] == "blocked"
        assert "administrator-controlled" in events[0]["detail"]["reason"]
        assert "docker" in events[0]["detail"]["reason"]
        assert "attacker/image" not in audit.text


def test_audit_store_failure_never_blocks_authentication(
    tmp_path: Path,
) -> None:
    """Broken telemetry must not mask the real authentication result."""
    with _client(tmp_path) as client:
        _register(client, "owner")
        with patch.object(
            client.app.state.operations,
            "record",
            side_effect=RuntimeError("database is locked"),
        ):
            granted = client.post(
                "/api/auth/login",
                json={"username": "owner", "password": "safe-password"},
            )
            rejected = client.post(
                "/api/auth/login",
                json={"username": "owner", "password": "wrong-password"},
            )

        assert granted.status_code == 200
        assert granted.json()["token"]
        assert rejected.status_code == 401


def test_audit_store_failure_keeps_runtime_error_status(
    tmp_path: Path,
) -> None:
    """Broken telemetry must not replace the real runtime error status."""
    with _client(tmp_path, provisioner_available=False) as client:
        token = _register(client, "owner")
        with patch.object(
            client.app.state.operations,
            "record",
            side_effect=RuntimeError("database is locked"),
        ):
            created = client.post(
                "/api/hub/runtimes",
                json={"runtime_id": "blocked-runtime"},
                headers=_headers(token),
            )

        assert created.status_code == 503
        assert "sandbox unavailable" in created.json()["detail"]


@pytest.mark.parametrize(
    ("start_path", "callback_path"),
    [
        (
            "/api/providers/openrouter/oauth/start",
            "/api/providers/openrouter/oauth/callback",
        ),
        (
            "/api/agents/default/mcp/oauth/start/test-client",
            "/api/mcp/oauth/callback",
        ),
    ],
)
def test_oauth_callback_route_is_stable_and_runtime_scoped(
    tmp_path: Path,
    start_path: str,
    callback_path: str,
) -> None:
    callback_urls: list[str] = []

    async def proxy_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            callback_url = request.headers["X-QwenPaw-Hub-OAuth-Callback-Url"]
            callback_urls.append(callback_url)
            assert callback_url.startswith(
                "https://qwenpaw.example.com/base/",
            )
            assert callback_url != "https://attacker.example/callback"
            return httpx.Response(
                200,
                stream=_ProxyStream(),
                headers={"Content-Type": "application/json"},
            )
        assert request.url.path == callback_path
        assert request.url.query == b"code=code-value&state=state-value"
        assert request.headers["X-QwenPaw-Runtime-Token"]
        return httpx.Response(
            200,
            text="callback complete",
            headers={"Content-Type": "text/html"},
        )

    config = HubConfig(
        control_plane=ControlPlaneConfig(
            public_base_url="https://qwenpaw.example.com/base",
        ),
    )
    transport = httpx.MockTransport(proxy_handler)
    with _client(tmp_path, transport, hub_config=config) as client:
        token = _register(client, "owner")
        started = client.post(
            start_path,
            headers={
                **_headers(token),
                "X-QwenPaw-Hub-OAuth-Callback-Url": (
                    "https://attacker.example/callback"
                ),
            },
        )
        assert started.status_code == 200

        relay_url = urlsplit(callback_urls[0])
        relay_path = relay_url.path.removeprefix("/base")
        assert "personal-" in relay_path
        callback = client.get(
            f"{relay_path}?code=code-value&state=state-value",
        )
        repeated = client.get(
            f"{relay_path}?code=code-value&state=state-value",
        )

        assert callback.status_code == 200
        assert callback.text == "callback complete"
        assert repeated.status_code == 200


def test_regular_runtime_callback_still_requires_login(
    hub_client: TestClient,
) -> None:
    response = hub_client.get(
        "/api/providers/openrouter/oauth/callback",
        params={"code": "value"},
    )

    assert response.status_code == 401


@pytest.mark.parametrize(f"protocol", [f"responses", f"anthropic"])
def test_hub_native_provider_dispatch_and_settlement(admin_client, protocol):
    client, token = admin_client
    headers = _headers(token)
    received = []

    def upstream(request):
        received.append(request)
        body = json.loads(request.content)
        if protocol == f"anthropic":
            assert request.url.path.endswith(f"/messages")
            assert request.headers[f"x-api-key"] == f"isolated-key"
            assert body[f"max_tokens"] == 16
            payload = {
                f"id": f"msg-1",
                f"content": [{f"type": f"text", f"text": f"OK"}],
                f"stop_reason": f"end_turn",
                f"usage": {
                    f"input_tokens": 3,
                    f"output_tokens": 1,
                    f"cache_read_input_tokens": 10,
                },
            }
        else:
            assert request.url.path.endswith(f"/responses")
            assert request.headers[f"authorization"] == f"Bearer isolated-key"
            assert body[f"max_output_tokens"] == 16
            payload = {
                f"id": f"resp-1",
                f"status": f"completed",
                f"output": [
                    {
                        f"type": f"message",
                        f"content": [
                            {f"type": f"output_text", f"text": f"OK"},
                        ],
                    },
                ],
                f"usage": {f"input_tokens": 13, f"output_tokens": 1},
            }
        return httpx.Response(200, json=payload)

    client.app.state.model_gateway.transport = httpx.MockTransport(upstream)
    connection = client.post(
        f"/api/hub/admin/model-connections",
        headers=headers,
        json={
            f"name": f"Custom",
            f"protocol": protocol,
            f"base_url": f"https://custom.example/v1",
            f"api_key": f"isolated-key",
            f"quota_scope": f"custom",
        },
    )
    assert connection.status_code == 200, connection.text
    model = client.post(
        f"/api/hub/admin/models",
        headers=headers,
        json={
            f"connection_id": connection.json()[f"id"],
            f"upstream_model": f"private-model",
            f"name": f"Shared model",
            f"input_token_limit": 4000,
            f"output_token_limit": 128,
            f"budget_verified": True,
        },
    )
    assert model.status_code == 200, model.text
    response = client.post(
        f"/api/hub/admin/models/{model.json()['id']}/test",
        headers=headers,
    )
    assert response.status_code == 200, response.text
    assert response.json()[f"usage"][f"total_tokens"] == 14
    assert response.json()[f"choices"][0][f"message"][f"content"] == f"OK"
    assert len(received) == 1
    with client.app.state.model_catalog.store.connect() as db:
        row = db.execute(f"SELECT status FROM hub_model_requests").fetchone()
        assert row[f"status"] != f"dispatched"


def test_pawapp_cleanup_cors_uses_explicit_origins(tmp_path):
    origin = "http://localhost:5173"
    with patch("qwenpaw.hub.control_app.CORS_ORIGINS", origin):
        with _client(tmp_path) as client:
            headers = {
                "Origin": origin,
                "Access-Control-Request-Method": "DELETE",
            }
            allowed = client.options(
                "/api/hub/pawapps/sessions",
                headers=headers,
            )
            assert allowed.status_code == 200
            assert allowed.headers["access-control-allow-origin"] == origin
            assert (
                allowed.headers["access-control-allow-credentials"] == "true"
            )
            headers["Origin"] = "https://untrusted.example"
            denied = client.options(
                "/api/hub/pawapps/sessions",
                headers=headers,
            )
            assert denied.status_code == 400
            assert "access-control-allow-origin" not in denied.headers


def test_preview_query_auth_reaches_real_file_route(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    target = workspace / "preview 中文.html"
    target.write_text("<html>preview-ok</html>", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("private", encoding="utf-8")
    monkeypatch.setattr(files, "_ALLOWED_ROOT", workspace)
    monkeypatch.setattr(
        files,
        "_is_preview_outside_workspace_allowed",
        lambda: False,
    )
    runtime = FastAPI()
    runtime.include_router(files.router, prefix="/api")
    with _client(tmp_path, httpx.ASGITransport(app=runtime)) as client:
        token = _register(client, "owner")
        url = f"/api/files/preview/{target}"
        assert client.get(url).status_code == 401
        assert client.get(url, params={"token": "invalid"}).status_code == 401
        response = client.get(url, params={"token": token})
        assert response.status_code == 200
        assert response.text == "<html>preview-ok</html>"
        assert client.head(url, params={"token": token}).status_code == 200
        assert (
            client.get(
                url,
                params={"token": token},
                headers={"Authorization": "Bearer invalid"},
            ).status_code
            == 401
        )
        assert (
            client.get(
                f"/api/files/preview/{outside}",
                params={"token": token},
            ).status_code
            == 403
        )
        assert (
            client.get(
                "/api/agents",
                params={"token": token},
            ).status_code
            == 401
        )


def test_legacy_pawapp_grant_is_static_only(tmp_path):
    async def proxy_handler(request):
        if request.url.path == "/api/pawapps/old_app":
            return httpx.Response(200, json={"id": "old_app"})
        assert request.url.path == "/api/pawapps/old_app/static/index.html"
        return httpx.Response(200, stream=_ProxyStream())

    with _client(tmp_path, httpx.MockTransport(proxy_handler)) as client:
        token = _register(client, "owner")
        granted = client.post(
            "/api/hub/pawapps/old_app/session",
            headers=_headers(token),
        )
        assert granted.status_code == 200
        assert client.get(
            "/api/pawapps/old_app/static/index.html",
        ).json() == {"product": "QwenPaw"}
        assert client.get("/api/agents").status_code == 401
        assert (
            client.get(
                "/api/pawapps/other/static/index.html",
            ).status_code
            == 401
        )


def test_hub_avatar_identity_is_scoped_to_authenticated_user(hub_client):
    """Avatar storage belongs to the Hub account, not its runtime."""
    owner_token = _register(hub_client, "avatar-owner")
    _, member_token = _create_user(hub_client, "avatar-member")
    endpoint = "/api/profile/avatars"
    data = (
        Path(__file__).resolve().parents[3]
        / "console/public/qwenpaw-avatar.gif"
    ).read_bytes()
    assert hub_client.get(endpoint).status_code == 401
    uploaded = hub_client.post(
        endpoint,
        content=data,
        headers=_headers(owner_token),
    )
    assert uploaded.status_code == 200
    identifier = uploaded.json()["selected"]
    assert (
        hub_client.get(
            f"{endpoint}/{identifier}",
            headers=_headers(owner_token),
        ).content
        == data
    )
    assert (
        hub_client.get(
            f"{endpoint}/{identifier}",
            headers=_headers(member_token),
        ).status_code
        == 404
    )
    assert (
        hub_client.put(
            f"{endpoint}/selection",
            json={"image_id": identifier},
            headers=_headers(member_token),
        ).status_code
        == 404
    )
    assert (
        hub_client.get(
            endpoint,
            headers=_headers(member_token),
        ).json()["history"]
        == []
    )
    assert (
        hub_client.put(
            f"{endpoint}/selection",
            json={"image_id": None},
            headers=_headers(owner_token),
        ).json()["selected"]
        is None
    )


@pytest.mark.parametrize(
    "entry",
    ["direct_https", "trusted_proxy", "untrusted_proxy", "http"],
)
def test_community_password_through_authenticated_hub(
    tmp_path,
    monkeypatch,
    entry,
):
    from unittest.mock import AsyncMock
    from qwenpaw.app import auth as runtime_auth
    from qwenpaw.app._app import app as production_app
    from qwenpaw.app.routers.community_connection import (
        router as community_router,
    )

    runtime = FastAPI(middleware=production_app.user_middleware)
    runtime.include_router(community_router, prefix="/api")
    service = SimpleNamespace(
        connect_password=AsyncMock(return_value={"connected": True}),
    )
    runtime.state.community_connection_service = service
    monkeypatch.setattr(runtime_auth, "is_auth_enabled", lambda: True)
    monkeypatch.setattr(runtime_auth, "has_registered_users", lambda: True)
    monkeypatch.setattr(
        runtime_auth,
        "_get_config_cached",
        lambda: (
            SimpleNamespace(
                security=SimpleNamespace(allow_no_auth_hosts=["127.0.0.1"]),
            ),
            [],
        ),
    )

    class Provisioner(_FakeProvisioner):
        def start(self, record, credentials):
            # Emulate the per-runtime token delivered by the real provisioner.
            monkeypatch.setenv(
                "QWENPAW_RUNTIME_INTERNAL_TOKEN",
                credentials["QWENPAW_RUNTIME_INTERNAL_TOKEN"],
            )
            return super().start(record, credentials)

    seen = []

    async def upstream(request):
        seen.append(request)
        assert request.url.host == "127.0.0.1"
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(
                app=runtime,
                client=("127.0.0.1", 12345),
            ),
        ) as client:
            response = await client.post(
                str(request.url),
                headers=request.headers,
                content=await request.aread(),
            )

        class BodyStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield response.content

        return httpx.Response(
            response.status_code,
            stream=BodyStream(),
            headers={"Content-Type": "application/json"},
        )

    trusted = ["127.0.0.1/32"] if entry == "trusted_proxy" else []
    config = HubConfig(
        control_plane=ControlPlaneConfig(
            public_base_url="https://public.example/base",
            security=AccessSecurityConfig(trusted_proxy_ips=trusted),
        ),
    )
    transport = httpx.MockTransport(upstream)
    with _client(
        tmp_path,
        transport,
        hub_config=config,
        runtime_provisioner=Provisioner(),
        client_address=("127.0.0.1", 50000),
    ) as client:
        token = _register(client, "owner")
        url = (
            "https" if entry == "direct_https" else "http"
        ) + "://public.example/api/community/connection/password"
        headers = {
            **_headers(token),
            "Origin": "https://public.example",
            "X-Forwarded-Host": "attacker.example",
        }
        if entry in {"trusted_proxy", "untrusted_proxy"}:
            headers["X-Forwarded-Proto"] = "https"
        response = client.post(
            url,
            headers=headers,
            json={"account": "test@example.invalid", "password": "dummy"},
        )
        assert response.status_code == 200
        service.connect_password.assert_awaited_once_with(
            "test@example.invalid",
            "dummy",
        )
        denied = client.post(
            url,
            json={"account": "test@example.invalid", "password": "dummy"},
        )
        assert denied.status_code == 401
        assert service.connect_password.await_count == 1


def test_auth_status_disables_local_bootstrap_when_ad_is_configured(
    hub_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert hub_client.get("/api/auth/status").json()["auth_sources"] == [
        "local",
    ]

    monkeypatch.setenv("QWENPAW_HUB_AD_BASE_DN", "DC=example,DC=test")
    monkeypatch.setenv("QWENPAW_HUB_AD_URL", "ldap://dc.example.test:389")
    status = hub_client.get("/api/auth/status")
    assert status.json()["auth_sources"] == ["ad"]
    assert status.json()["has_users"] is False
    assert status.json()["bootstrap_required"] is False
    assert status.json()["registration_enabled"] is False
    assert "dc.example.test" not in status.text
    assert "DC=example" not in status.text
    assert (
        hub_client.post(
            "/api/auth/register",
            json={"username": "owner", "password": "safe-password"},
        ).status_code
        == 403
    )


def test_hub_login_validation_does_not_return_password(
    hub_client: TestClient,
) -> None:
    password = "test-value-for-credential-redaction"
    response = hub_client.post("/api/auth/login", json={"password": password})
    assert response.status_code == 422
    assert password not in response.text


def test_ad_login_creates_identity_and_account_mutations_return_forbidden(
    admin_client,
    monkeypatch,
):
    client, local_token = admin_client
    monkeypatch.setenv("QWENPAW_HUB_AD_URL", "ldaps://dc.example.test")
    credentials = {
        "username": "MEMBER@example.test",
        "password": "secret",
        "auth_source": "ad",
    }
    assert (
        client.get(
            "/api/hub/me",
            headers={"Authorization": f"Bearer {local_token}"},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/auth/login",
            json={**credentials, "auth_source": "local"},
        ).status_code
        == 401
    )
    with patch(
        "qwenpaw.hub.auth.ActiveDirectory.authenticate",
        side_effect=DirectoryUnavailable("sensitive connection details"),
    ):
        unavailable = client.post("/api/auth/login", json=credentials)
    assert unavailable.status_code == 503
    assert unavailable.json()["detail"] == "Active Directory is unavailable."
    member = DirectoryIdentity(uuid.uuid4(), "member@example.test", False)
    administrator = DirectoryIdentity(uuid.uuid4(), "admin@example.test", True)
    with patch(
        "qwenpaw.hub.auth.ActiveDirectory.authenticate",
        side_effect=[member, administrator],
    ) as verify:
        result = client.post("/api/auth/login", json=credentials)
        assert result.status_code == 200
        verify.assert_called_once_with(
            credentials["username"],
            credentials["password"],
        )
        admin_login = client.post(
            "/api/auth/login",
            json={**credentials, "username": administrator.upn},
        )
        assert admin_login.status_code == 200
    user = result.json()["user"]
    assert user["username"] == member.upn
    assert user["auth_source"] == "ad"
    assert user["role"] == "user"
    assert admin_login.json()["user"]["role"] == "admin"
    admin_headers = {"Authorization": f"Bearer {admin_login.json()['token']}"}
    audit = client.get(
        "/api/hub/admin/audit?action=auth.login",
        headers=admin_headers,
    ).json()["items"]
    assert any(
        event["detail"].get("reason") == "directory_unavailable"
        and event["detail"].get("requested_auth_source") == "ad"
        for event in audit
    )
    assert any(event["detail"].get("auth_source") == "ad" for event in audit)
    member_headers = {"Authorization": f"Bearer {result.json()['token']}"}
    assert (
        client.get("/api/hub/me", headers=member_headers).json()["user_id"]
        == user["user_id"]
    )
    assert (
        client.post(
            "/api/hub/me/password",
            headers=member_headers,
            json={"new_password": "replacement"},
        ).status_code
        == 403
    )
    account = f"/api/hub/admin/users/{user['user_id']}"
    for method, path, body in (
        (
            "POST",
            "/api/hub/admin/users",
            {"username": "local", "password": "12345678"},
        ),
        ("PATCH", account, {"disabled": True, "role": "admin"}),
        ("POST", f"{account}/password", {"new_password": "replacement"}),
        ("GET", "/api/hub/admin/invite-batches", None),
        ("POST", "/api/hub/admin/invite-batches", {"request_id": "blocked-1"}),
        ("POST", "/api/hub/admin/invite-batches/test/revoke", None),
    ):
        denied = client.request(method, path, json=body, headers=admin_headers)
        assert denied.status_code == 403, (method, path, denied.text)
    users = client.get("/api/hub/admin/users", headers=admin_headers).json()
    assert {item["username"] for item in users["items"]} == {
        member.upn,
        administrator.upn,
    }
    settings = client.get(
        "/api/hub/admin/settings",
        headers=admin_headers,
    ).json()
    settings["config"]["control_plane"]["registration"]["mode"] = "open"
    assert (
        client.put(
            "/api/hub/admin/settings",
            headers=admin_headers,
            json={
                "config": settings["config"],
                "revision": settings["revision"],
            },
        ).status_code
        == 403
    )


def test_managed_enterprise_query_checks_model_and_runtime_before_delivery(
    tmp_path,
    monkeypatch,
):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    from qwenpaw.enterprise_chat import (
        MANAGED_QUERY_CONTRACT,
        QUERY_CONTRACT_HEADER,
        QUERY_CONTRACT_PATH,
        QUERY_PATH,
        TOOL_PATH,
        TURN_HEADER,
    )
    from qwenpaw.hub.model_service.api_models import ModelBody
    from qwenpaw.hub.model_service.catalog import ModelCatalog

    database = tmp_path / "control.db"
    catalog = ModelCatalog(
        GovernanceStore(database),
        TenantCredentialVault(database, tmp_path / "secrets" / ".vault_key"),
    )
    connection = catalog.save_connection(
        ConnectionBody(
            name="Organization",
            base_url="https://model.example.test",
            api_key="fixture",
            quota_scope="enterprise",
        ),
    )
    model = ModelBody(
        connection_id=connection["id"],
        name="Approved",
        upstream_model="fixture-chat",
        supports_tool_calling=True,
    )
    model_id = catalog.save_model(model)["id"]
    key_file = tmp_path / "private.pem"
    key_file.write_bytes(
        rsa.generate_private_key(
            public_exponent=65537,
            key_size=2048,
        ).private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )
    status_file = tmp_path / "status"
    status_file.write_text("s" * 64)
    config = tmp_path / "enterprise.json"
    config.write_text(
        json.dumps(
            {
                "issuer": "https://hub.example.test/identity",
                "instance": "managed-test",
                "signing_key_file": str(key_file),
                "workload_status_secret_file": str(status_file),
                "jira_endpoint": "https://gateway.example.test/mcp/acme/jira/modern",
                "chat_tools_enabled": True,
                "chat_model_id": model_id,
            },
        ),
    )
    monkeypatch.setenv("QWENPAW_HUB_ENTERPRISE_CONFIG_FILE", str(config))

    current_runtime = False
    revoke_on_forward = False
    forwarded = []

    def revoke_model():
        _, current, _ = catalog.resolve("fixture", model_id)
        catalog.save_model(
            model.model_copy(
                update={"revision": current["revision"], "enabled": False},
            ),
            model_id,
        )

    async def runtime(request):
        if request.url.path == f"/api/{QUERY_CONTRACT_PATH}":
            assert request.method == "GET"
            assert await request.aread() == b""
            assert request.headers.get("X-QwenPaw-Runtime-Token")
            assert TURN_HEADER not in request.headers
            if current_runtime:
                return httpx.Response(
                    204,
                    headers={QUERY_CONTRACT_HEADER: MANAGED_QUERY_CONTRACT},
                )
            return httpx.Response(404)
        assert request.url.path == f"/api/{QUERY_PATH}"
        forwarded.append(request.headers[TURN_HEADER])
        assert json.loads(await request.aread())["question"] == "Read OPS-7"
        if revoke_on_forward:
            revoke_model()
        return httpx.Response(200, stream=_ProxyStream())

    def jira(request):
        call = json.loads(request.content)
        assert call["params"]["name"] == "get_jira_issue"
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": call["id"],
                "result": {
                    "structuredContent": {
                        "issue_key": "OPS-7",
                        "summary": "Authorized fixture",
                    },
                },
            },
        )

    with _client(
        tmp_path,
        httpx.MockTransport(runtime),
        enterprise_transport=httpx.MockTransport(jira),
    ) as client:
        token, _ = _ad_session_with_reader(client, monkeypatch)
        employee = _headers(token)
        assert client.get("/api/hub/enterprise", headers=employee).json()[
            "chat_model_managed"
        ]
        assert (
            client.get(
                f"/api/{QUERY_CONTRACT_PATH}",
                headers=employee,
            ).status_code
            == 404
        )
        path = f"/api/{QUERY_PATH}"
        body = {"agent_id": "fixture", "question": "Read OPS-7"}
        assert (
            client.post(path, headers=employee, json=body).status_code == 503
        )
        assert not forwarded

        current_runtime = True
        assert (
            client.post(path, headers=employee, json=body).json()["product"]
            == "QwenPaw"
        )
        grant = forwarded[0]
        state = client.app.state
        claims = state.auth_service.read_token_payload(grant)
        assert claims["model_id"] == model_id
        (record,) = state.runtime_service.registry.list()
        runtime_token = state.model_catalog.issue_token(record)
        headers = {**_headers(runtime_token), TURN_HEADER: grant}
        data = {"project": "OPS", "issue": "OPS-7"}
        with TestClient(state.model_listener.app) as listener:
            tool = TOOL_PATH + "/jira"
            assert (
                listener.post(tool, headers=headers, json=data).json()[
                    "summary"
                ]
                == "Authorized fixture"
            )
            mismatched_grant = state.auth_service.sign_token_payload(
                {**claims, "model_id": None},
            )
            assert (
                listener.post(
                    tool,
                    headers={
                        **headers,
                        TURN_HEADER: mismatched_grant,
                    },
                    json=data,
                ).status_code
                == 401
            )
            revoke_on_forward = True
            denied = client.post(path, headers=employee, json=body)
            assert denied.status_code == 403
            assert "QwenPaw" not in denied.text
            assert (
                listener.post(tool, headers=headers, json=data).status_code
                == 403
            )
            assert (
                client.post(path, headers=employee, json=body).status_code
                == 403
            )
            assert len(forwarded) == 2


def test_employee_enterprise_access_uses_current_directory_identity(
    tmp_path,
    monkeypatch,
):
    import jwt
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    private_key = rsa.generate_private_key(
        public_exponent=65537,
        key_size=2048,
    )
    key_path = tmp_path / "issuer.pem"
    key_path.write_bytes(
        private_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )
    secret = "s" * 48
    status_path = tmp_path / "status"
    status_path.write_text(secret)
    akb_path = tmp_path / "akb"
    akb_path.write_text("test-employee-api-key")
    config = tmp_path / "enterprise.json"
    config.write_text(
        json.dumps(
            {
                "issuer": "https://hub.example.test/identity",
                "instance": "qwenpaw-test",
                "signing_key_file": str(key_path),
                "workload_status_secret_file": str(status_path),
                "knowledge": {
                    "origin": "https://akb.example.test",
                    "audience": "akb",
                    "api_key_file": str(akb_path),
                },
                "jira_endpoint": "https://mcp.example.test/mcp/acme/jira/modern",
                "jira_browse_url": "https://jira.example.test/tracker/",
                "oa_endpoint": "https://mcp.example.test/mcp/acme/oa/modern",
                "chat_tools_enabled": True,
            },
        ),
    )
    monkeypatch.setenv("QWENPAW_HUB_ENTERPRISE_CONFIG_FILE", str(config))
    employees = {}
    received_jtis = set()
    pending = set()
    order_payloads = []
    extra_libraries = []
    unavailable_libraries = set()
    searched_libraries = []
    jira_reads = []
    jira_failures = {}

    def upstream(request: httpx.Request) -> httpx.Response:
        if request.url.host == "akb.example.test":
            assert request.headers["X-API-Key"] == "test-employee-api-key"
            claims = jwt.decode(
                request.headers["X-QwenPaw-Identity"],
                private_key.public_key(),
                algorithms=["RS256"],
                audience="akb",
            )
            employee = employees[claims["sub"]]
            assert claims["qwenpaw_instance_id"] == "qwenpaw-test"
            assert claims["jti"] not in received_jtis
            received_jtis.add(claims["jti"])
            library = "KB_" + employee.upper()
            allowed_libraries = [
                library,
                *(extra_libraries if employee == "alice" else []),
            ]
            if request.method == "GET":
                data = [
                    {
                        "knowledgeBaseId": item,
                        "name": "Handbook"
                        if item == "KB_SHARED"
                        else "Procurement",
                        "description": "Purchase policy",
                    }
                    for item in allowed_libraries
                ]
                return httpx.Response(
                    200,
                    json={"success": True, "data": data},
                )
            requested = json.loads(request.content)["knowledgeBaseId"]
            assert requested in allowed_libraries
            searched_libraries.append(requested)
            if requested in unavailable_libraries:
                return httpx.Response(503)
            knowledge_data: dict[str, list[dict]] = {
                "chunks": [{"content": employee + " policy"}],
            }
            if request.url.params.get("view") == "excerpt":
                knowledge_data["chunks"][0].update(
                    {
                        "title": "Purchasing handbook",
                        "metadata": {
                            "source_name": "Procurement office",
                            "page_no": 2,
                            "evidence_code": "EV_GUIDE_02",
                            "source_uri": "internal-storage://restricted",
                            "permission_tags": [secret],
                        },
                    },
                )
            return httpx.Response(
                200,
                json={"success": True, "data": knowledge_data},
            )

        encoded = request.headers["Authorization"].removeprefix("Bearer ")
        assert jwt.get_unverified_header(encoded)["typ"] == "at+jwt"
        claims = jwt.decode(
            encoded,
            private_key.public_key(),
            algorithms=["RS256"],
            audience=str(request.url),
        )
        employee = employees[claims["client_id"]]
        assert claims["sub"] == claims["client_id"]
        assert len(claims["workload_generation"]) == 64
        call = json.loads(request.content)
        assert request.headers["Mcp-Method"] == call["method"]
        if call["method"] == "tools/list":
            if employee == "admin":
                if str(request.url).endswith("/oa/modern"):
                    return httpx.Response(429, json={"secret": secret})
                if not call["params"].get("cursor"):
                    result = {
                        "tools": [{"name": "get_jira_issue"}],
                        "nextCursor": "second",
                    }
                else:
                    assert call["params"]["cursor"] == "second"
                    result = {"tools": [{"name": "list_jira_issues"}]}
            else:
                if str(request.url).endswith("/oa/modern"):
                    return httpx.Response(403, json={"private": secret})
                result = {
                    "tools": [
                        {
                            "name": "get_jira_issue",
                            "_meta": {
                                "io.enterprisemcp/jiraProjectGrants": ["OPS"],
                            },
                        },
                    ],
                }
                if (
                    call["params"]["_meta"].get(
                        "io.enterprisemcp/includeJiraProjectGrants",
                    )
                    and employee == "alice"
                ):
                    result["tools"].append(
                        {
                            "name": "search_jira_issues",
                            "_meta": {
                                "io.enterprisemcp/jiraProjectGrants": ["OPS"],
                            },
                        },
                    )
        elif call["method"] == "resources/read":
            assert request.headers["Mcp-Name"] == call["params"]["uri"]
            result = {
                "contents": [{"text": json.dumps({"state": "APPROVED"})}],
            }
        else:
            arguments = call["params"]["arguments"]
            key = call["params"]["name"]
            assert request.headers["Mcp-Name"] == key
            if key == "get_jira_issue":
                issue = arguments["issue_key"]
                jira_reads.append((employee, issue))
                if issue in jira_failures:
                    return httpx.Response(jira_failures[issue])
                data = (
                    {"code": "ASSET_UNAVAILABLE"}
                    if arguments["issue_key"] == "OPS-9"
                    else {
                        "summary": employee + " Jira issue",
                        "issue_key": arguments["issue_key"],
                        "asset_id": arguments["asset_id"],
                        "status": "Open",
                        "issue_type": "Task",
                    }
                )
            elif key == "list_jira_issues":
                data = {"asset_id": arguments["asset_id"], "issues": []}
            elif key == "search_jira_issues":
                if employee != "alice" or arguments["asset_id"] != "OPS":
                    data = {"code": "ASSET_UNAVAILABLE"}
                else:
                    assert arguments["updated_within_days"] == 30
                    data = {
                        "asset_id": "OPS",
                        "start_at": arguments["start_at"],
                        "has_more": False,
                        "issues": [
                            {
                                "issue_key": "OPS-41"
                                if arguments["start_at"] == 10
                                else "OTHER-41",
                                "summary": "New project results",
                                "status": "Open",
                                "issue_type": "Task",
                                "internal": secret,
                            },
                        ],
                    }
            elif key == "get_oa_work_order":
                data = {"asset_id": "OA-1", "version": 1, "status": "PENDING"}
            else:
                assert key == "process_oa_work_order"
                order_payloads.append(arguments)
                request_key = arguments["request_key"]
                if request_key in pending:
                    data = {"outcome": "APPLIED", "receipt_id": "fixture"}
                else:
                    pending.add(request_key)
                    data = {
                        "code": "WRITE_APPROVAL_REQUIRED",
                        "write_request_id": "fixture",
                    }
            result = {"structuredContent": data}
        return httpx.Response(
            200,
            json={"jsonrpc": "2.0", "id": call["id"], "result": result},
        )

    from qwenpaw.enterprise_chat import (
        QUERY_ID_HEADER,
        QUERY_PATH,
        TOOL_PATH,
        TURN_HEADER,
    )

    turn_headers = []

    async def runtime(request):
        content = await request.aread()
        turn_headers.append(request.headers.get(TURN_HEADER))
        if b"transport-timeout-fixture" in content:
            raise httpx.ConnectTimeout("fixture timeout", request=request)
        return httpx.Response(200, stream=_ProxyStream())

    with _client(
        tmp_path,
        httpx.MockTransport(runtime),
        enterprise_transport=httpx.MockTransport(upstream),
    ) as client:
        assert client.get("/api/hub/enterprise").status_code == 401
        alice_token, lookup = _ad_session_with_reader(client, monkeypatch)
        alice_identity = lookup.return_value
        alice = client.get("/api/hub/me", headers=_headers(alice_token)).json()
        bob_identity = DirectoryIdentity(
            uuid.uuid4(),
            "bob@example.test",
            False,
        )
        identities = {
            alice_identity.object_guid: alice_identity,
            bob_identity.object_guid: bob_identity,
        }
        lookup.side_effect = identities.get
        bob_token = _ad_session(client, monkeypatch, bob_identity)
        bob = client.get("/api/hub/me", headers=_headers(bob_token)).json()
        grants = {}
        for name, user, token in [
            ("alice", alice, alice_token),
            ("bob", bob, bob_token),
        ]:
            headers = _headers(token)
            info = client.get("/api/hub/enterprise", headers=headers).json()
            employees[user["user_id"]] = employees[info["client_id"]] = name
            grants[name] = info["client_id"]

        alice_headers = _headers(alice_token)
        bob_headers = _headers(bob_token)
        path = "/api/hub/enterprise"
        with patch(
            "qwenpaw.hub.ad_auth.ActiveDirectory.probe_session_reader",
        ) as reader_probe:
            report = client.post(path + "/me/check", headers=bob_headers)
            reader_probe.assert_not_called()
        assert (
            report.status_code == 200
            and "no-store" in report.headers["Cache-Control"]
        )
        assert report.json()["checks"] == {
            "knowledge": {"status": "ready", "base_count": 1},
            "jira": {"status": "partial", "visible_tools": ["get_jira_issue"]},
            "oa": {"status": "access_denied"},
        }
        assert "KB_BOB" not in report.text and secret not in report.text
        assert not order_payloads
        assert (
            client.post(
                path + "/knowledge/search",
                headers=alice_headers,
                json={
                    "question": "Purchase",
                    "base": "KB_BOB",
                },
            ).status_code
            == 403
        )
        assert (
            client.post(
                path + "/knowledge/search",
                headers=bob_headers,
                json={
                    "question": "Purchase",
                },
            ).json()["results"][0]["chunks"][0]["content"]
            == "bob policy"
        )
        extra_libraries.append("KB_SHARED")
        presets = path + "/knowledge/presets"
        preset = client.post(
            presets,
            headers=alice_headers,
            json={
                "name": "Monthly review",
                "bases": ["KB_SHARED"],
                "top_k": 2,
            },
        )
        assert preset.status_code == 201
        preset_id = preset.json()["preset_id"]
        preset_url = presets + "/" + preset_id
        assert (
            client.post(
                presets,
                headers=alice_headers,
                json={
                    "name": "Outside scope",
                    "bases": ["KB_BOB"],
                },
            ).status_code
            == 403
        )
        assert (
            client.patch(
                preset_url,
                headers=alice_headers,
                json={"name": "Operations"},
            ).json()["name"]
            == "Operations"
        )
        assert client.put(
            preset_url + "/default",
            headers=alice_headers,
            json={"enabled": True},
        ).json()["is_default"]
        applied = client.post(
            preset_url + "/apply",
            headers=alice_headers,
        ).json()
        assert (
            applied["top_k"] == 2
            and applied["libraries"][0]["id"] == "KB_SHARED"
        )
        preset_scope = preset_url + "/scope"
        replacement = {"bases": ["KB_SHARED", "KB_ALICE"], "top_k": 4}
        assert client.get(preset_scope, headers=bob_headers).status_code == 404
        assert (
            client.put(
                preset_scope,
                headers=bob_headers,
                json=replacement,
            ).status_code
            == 404
        )
        assert (
            client.put(
                preset_scope,
                headers=alice_headers,
                json={"bases": []},
            ).status_code
            == 422
        )
        amended = client.put(
            preset_scope,
            headers=alice_headers,
            json=replacement,
        )
        assert amended.json() == {
            **replacement,
            "preset_id": preset_id,
            "name": "Operations",
            "is_default": True,
        }
        review = client.get(preset_scope, headers=alice_headers)
        assert "no-store" in review.headers["Cache-Control"]
        assert review.json()["unavailable_count"] == 0
        assert [
            row["id"] for row in review.json()["available"]
        ] == replacement["bases"]
        excerpts = path + "/knowledge/excerpts"
        search = {"question": "Purchase", "bases": ["KB_SHARED", "KB_ALICE"]}
        response = client.post(excerpts, headers=alice_headers, json=search)
        assert "no-store" in response.headers["Cache-Control"]
        receipt_id = response.headers[QUERY_ID_HEADER]
        assert receipt_id == response.json()["query_id"]
        metadata = client.get(
            path + "/me/queries/" + receipt_id,
            headers=alice_headers,
        )
        assert metadata.status_code == 200
        assert metadata.json()["source"] == "knowledge_console"
        assert (
            metadata.json()["reads"]
            == [{"service": "knowledge", "status": 200}] * 2
        )
        assert (
            "Purchase" not in metadata.text and "KB_ALICE" not in metadata.text
        )
        attachment = client.get(
            path + "/me/queries/" + receipt_id + "/download",
            headers=alice_headers,
        )
        assert attachment.json() == metadata.json()
        assert (
            attachment.headers["Content-Disposition"]
            == f'attachment; filename="enterprise-query-{receipt_id}.json"'
        )
        assert "no-store" in attachment.headers["Cache-Control"]

        recent = client.get(
            path + "/me/queries",
            headers=alice_headers,
            params={"source": "knowledge_console"},
        ).json()["items"]
        assert [item["query_id"] for item in recent] == [receipt_id]
        assert (
            client.get(
                path + "/me/queries",
                headers=alice_headers,
                params={"source": "unknown"},
            ).status_code
            == 422
        )

        assert [
            row["base"]["id"] for row in response.json()["results"]
        ] == search["bases"]
        assert response.json()["results"][0]["chunks"][0] == {
            "content": "alice policy",
            "title": "Purchasing handbook",
            "truncated": False,
            "source_name": "Procurement office",
            "page_no": 2,
            "evidence_code": "EV_GUIDE_02",
        }
        assert secret not in response.text
        before = list(searched_libraries)
        for invalid in (
            {"base": "KB_ALICE"},
            {"bases": ["KB_ALICE", "KB_ALICE"]},
            {"bases": []},
        ):
            assert (
                client.post(
                    excerpts,
                    headers=alice_headers,
                    json={**search, **invalid},
                ).status_code
                == 422
            )
        assert (
            client.post(
                excerpts,
                headers=alice_headers,
                json={
                    **search,
                    "bases": ["KB_ALICE", "KB_BOB"],
                },
            ).status_code
            == 403
        )
        assert searched_libraries == before
        unavailable_libraries.add("KB_SHARED")
        partial = client.post(
            excerpts,
            headers=alice_headers,
            json=search,
        ).json()
        assert partial["unavailable"] == ["KB_SHARED"]
        assert partial["failures"] == [
            {"base_id": "KB_SHARED", "status": 502, "reason": "unavailable"},
        ]
        assert partial["results"][0]["base"]["id"] == "KB_ALICE"
        exported = client.post(
            excerpts + "/download",
            headers=alice_headers,
            json={
                "question": "Download this private test",
                "base": "KB_ALICE",
                "top_k": 1,
            },
        )
        assert (
            exported.status_code == 200
            and "attachment" in exported.headers["Content-Disposition"]
        )
        assert "Download this private test" not in exported.text
        assert exported.json()["results"][0]["base"]["id"] == "KB_ALICE"
        assert (
            client.post(
                excerpts + "/download",
                headers=alice_headers,
                json={
                    "question": "Purchase",
                    "base": "KB_BOB",
                },
            ).status_code
            == 403
        )

        single = client.post(
            excerpts,
            headers=alice_headers,
            json={
                "question": "Purchase",
                "base": "KB_ALICE",
                "top_k": 1,
            },
        ).json()
        assert single["top_k"] == 1
        history = path + "/me/query-history"
        date = metadata.json()["created_at"][:10]
        query = {
            "limit": 1,
            "source": "knowledge_console",
            "since": date,
            "until": date,
            "outcome": "success",
        }
        first = client.get(history, headers=alice_headers, params=query).json()
        assert (
            first["items"][0]["query_id"] == single["query_id"]
            and first["next_before"] == single["query_id"]
        )
        second = client.get(
            history,
            headers=alice_headers,
            params={**query, "before": first["next_before"]},
        ).json()
        assert (
            second["items"]
            and second["items"][0]["query_id"] != first["items"][0]["query_id"]
        )
        assert (
            client.get(
                history,
                headers=alice_headers,
                params={
                    **query,
                    "before": first["next_before"],
                    "outcome": "error",
                },
            ).status_code
            == 404
        )
        assert (
            client.get(
                history,
                headers=alice_headers,
                params={"since": "2026-02-01", "until": "2026-01-01"},
            ).status_code
            == 422
        )

        assert (
            client.post(
                excerpts,
                headers=alice_headers,
                json={**search, "top_k": 6},
            ).status_code
            == 422
        )
        assert [item["id"] for item in single["selected"]] == ["KB_ALICE"]
        plan = path + "/knowledge/plan"
        before = list(searched_libraries)
        extra_libraries.extend(["KB_EXTRA1", "KB_EXTRA2", "KB_EXTRA3"])
        catalog = path + "/knowledge/catalog"
        filtered = client.get(
            catalog,
            headers=alice_headers,
            params={"q": " EXTRA ", "limit": 2},
        )
        assert "no-store" in filtered.headers["Cache-Control"]
        assert (
            filtered.json()["total"] == 3
            and filtered.json()["next_offset"] == 2
        )
        next_page = client.get(
            catalog,
            headers=alice_headers,
            params={"q": "extra", "limit": 2, "offset": 2},
        ).json()
        assert [item["id"] for item in next_page["items"]] == ["KB_EXTRA3"]
        assert next_page["next_offset"] is None
        assert client.get(
            catalog,
            headers=alice_headers,
            params={"q": "kb_bob"},
        ).json() == {
            "items": [],
            "total": 0,
            "next_offset": None,
        }
        planned = client.post(
            plan,
            headers=alice_headers,
            json={"question": "Handbook"},
        )
        assert (
            planned.status_code == 200
            and "no-store" in planned.headers["Cache-Control"]
        )
        assert (
            planned.json()["mode"] == "automatic"
            and planned.json()["omitted"] == 1
        )
        assert [row["id"] for row in planned.json()["selected"]] == [
            "KB_SHARED",
            "KB_ALICE",
            "KB_EXTRA1",
            "KB_EXTRA2",
        ]
        assert (
            client.post(
                plan,
                headers=alice_headers,
                json={
                    "question": "Handbook",
                    "bases": ["KB_BOB"],
                },
            ).status_code
            == 403
        )
        assert searched_libraries == before
        extra_libraries.clear()
        unavailable_libraries.clear()
        assert (
            client.post(
                preset_url + "/apply",
                headers=alice_headers,
            ).status_code
            == 403
        )
        review = client.get(preset_scope, headers=alice_headers).json()
        assert (
            review["mode"] == "selected" and review["unavailable_count"] == 1
        )
        assert [row["id"] for row in review["available"]] == ["KB_ALICE"]
        assert (
            client.put(
                preset_scope,
                headers=alice_headers,
                json=replacement,
            ).status_code
            == 403
        )
        assert client.get(preset_scope, headers=alice_headers).json() == review
        assert (
            client.put(
                preset_scope,
                headers=alice_headers,
                json={"bases": ["KB_ALICE"], "top_k": 4},
            ).status_code
            == 200
        )
        assert client.post(
            preset_url + "/apply",
            headers=alice_headers,
        ).json()["bases"] == ["KB_ALICE"]
        assert (
            client.put(
                preset_scope,
                headers=alice_headers,
                json={"bases": [], "top_k": 4},
            ).status_code
            == 200
        )
        assert client.get(preset_scope, headers=alice_headers).json() == {
            "mode": "automatic",
            "available": [],
            "unavailable_count": 0,
            "catalog_count": 1,
        }
        assert (
            client.delete(preset_url, headers=alice_headers).status_code == 204
        )
        assert client.get(presets, headers=alice_headers).json()["items"] == []
        assert (
            client.post(
                excerpts,
                headers=alice_headers,
                json={
                    "question": "Purchase",
                    "bases": ["KB_SHARED"],
                },
            ).status_code
            == 403
        )
        assert client.get(
            path + "/jira/projects",
            headers=alice_headers,
        ).json() == [
            {"key": "OPS", "query": True, "recent": False, "search": True},
        ]
        jira_search = {
            "project": "OPS",
            "start_at": 10,
            "updated_within_days": 30,
        }
        assert (
            client.get(path, headers=alice_headers).json()["jira_browse_url"]
            == "https://jira.example.test/tracker"
        )
        bookmark = path + "/jira/bookmarks"
        assert (
            client.put(bookmark + "/OPS-9", headers=alice_headers).status_code
            == 403
        )
        assert (
            client.put(bookmark + "/OPS-41", headers=alice_headers).status_code
            == 204
        )
        assert (
            client.put(bookmark + "/OPS-41", headers=alice_headers).status_code
            == 204
        )
        marked = client.get(
            bookmark,
            headers=alice_headers,
            params={"project": "OPS"},
        ).json()["items"]
        assert (
            len(marked) == 1
            and marked[0]["issue_key"] == "OPS-41"
            and marked[0]["query_granted"]
        )
        assert "summary" not in marked[0]
        assert (
            client.get(
                bookmark,
                headers=alice_headers,
                params={"project": "FIN"},
            ).json()["items"]
            == []
        )
        assert (
            client.post(
                bookmark + "/OPS-41/open",
                headers=alice_headers,
            ).json()["issue_key"]
            == "OPS-41"
        )
        batch_bookmarks = {"issue_keys": ["OPS-42", "OPS-41", "OPS-41"]}
        before_jira = len(jira_reads)
        checked = client.post(
            bookmark + "/check",
            headers=alice_headers,
            json=batch_bookmarks,
        )
        assert checked.json() == {
            "items": [
                {"issue_key": "OPS-42", "state": "unavailable"},
                {"issue_key": "OPS-41", "state": "readable"},
            ],
        }
        assert "no-store" in checked.headers["Cache-Control"]
        assert (
            client.post(
                bookmark + "/check",
                headers=bob_headers,
                json=batch_bookmarks,
            ).json()["items"][-1]["state"]
            == "unavailable"
        )
        assert jira_reads[before_jira:] == [("alice", "OPS-41")]
        assert (
            client.post(
                bookmark + "/check",
                headers=alice_headers,
                json={"issue_keys": ["OPS-41"] * 11},
            ).status_code
            == 422
        )
        jira_failures["OPS-41"] = 502
        assert (
            client.post(
                bookmark + "/check",
                headers=alice_headers,
                json=batch_bookmarks,
            ).json()["items"][-1]["state"]
            == "unconfirmed"
        )
        jira_failures["OPS-41"] = 403
        assert (
            client.post(
                bookmark + "/check",
                headers=alice_headers,
                json=batch_bookmarks,
            ).json()["items"][-1]["state"]
            == "unavailable"
        )
        assert (
            client.post(
                bookmark + "/remove",
                headers=alice_headers,
                json=batch_bookmarks,
            ).status_code
            == 404
        )
        assert (
            client.get(bookmark, headers=alice_headers).json()["items"]
            == marked
        )
        assert (
            client.post(
                bookmark + "/remove",
                headers=bob_headers,
                json={"issue_keys": ["OPS-41"]},
            ).status_code
            == 404
        )
        assert (
            client.post(
                bookmark + "/remove",
                headers=alice_headers,
                json={"issue_keys": ["OPS-41"]},
            ).status_code
            == 204
        )
        jira_failures.clear()
        assert (
            client.put(bookmark + "/OPS-41", headers=alice_headers).status_code
            == 204
        )
        assert (
            client.delete(
                bookmark + "/OPS-41",
                headers=alice_headers,
            ).status_code
            == 204
        )
        assert (
            client.post(
                bookmark + "/OPS-41/open",
                headers=alice_headers,
            ).status_code
            == 404
        )
        page = client.post(
            path + "/jira/search",
            headers=alice_headers,
            json=jira_search,
        )
        assert page.json() == {
            "asset_id": "OPS",
            "start_at": 10,
            "has_more": False,
            "issues": [
                {
                    "issue_key": "OPS-41",
                    "summary": "New project results",
                    "status": "Open",
                    "issue_type": "Task",
                },
            ],
        }
        assert "no-store" in page.headers["Cache-Control"]
        search_id = page.headers[QUERY_ID_HEADER]
        assert (
            client.post(
                path + "/jira/search",
                headers=alice_headers,
                json={**jira_search, "start_at": 11},
            ).status_code
            == 502
        )
        assert (
            client.post(
                path + "/jira/search",
                headers=alice_headers,
                json={**jira_search, "project": "FIN"},
            ).status_code
            == 403
        )
        for invalid in (
            {"start_at": "10"},
            {"start_at": 991},
            {"updated_within_days": 1},
            {"jql": "irrelevant"},
        ):
            assert (
                client.post(
                    path + "/jira/search",
                    headers=alice_headers,
                    json={**jira_search, **invalid},
                ).status_code
                == 422
            )
        assert (
            client.post(
                path + "/jira/query",
                headers=alice_headers,
                json={
                    "project": "OPS",
                    "issue": "OPS-1",
                },
            ).json()["summary"]
            == "alice Jira issue"
        )
        assert (
            client.post(
                path + "/jira/query",
                headers=alice_headers,
                json={
                    "project": "OPS",
                    "issue": "FIN-1",
                },
            ).status_code
            == 422
        )
        recent_jira = client.post(
            path + "/jira/query",
            headers=alice_headers,
            json={"project": "OPS"},
        )
        assert (
            recent_jira.status_code == 200
            and recent_jira.json()["issues"] == []
        )
        failed_read = client.post(
            path + "/jira/query",
            headers=alice_headers,
            json={
                "project": "OPS",
                "issue": "OPS-9",
            },
        )
        assert (
            failed_read.status_code == 200
            and failed_read.json()["code"] == "ASSET_UNAVAILABLE"
        )
        jira_id = failed_read.headers[QUERY_ID_HEADER]
        invalid = client.post(
            path + "/jira/query",
            headers=alice_headers,
            json={"project": "OPS", "issue": "FIN-1"},
        )
        invalid_id = invalid.headers[QUERY_ID_HEADER]
        receipts = path + "/me/queries/"
        assert (
            client.get(receipts + invalid_id, headers=alice_headers).json()[
                "reads"
            ]
            == []
        )
        assert client.get(
            receipts + jira_id + "/download",
            headers=alice_headers,
        ).json()["reads"] == [{"service": "jira", "status": 403}]
        assert (
            client.get(receipts + jira_id, headers=bob_headers).status_code
            == 404
        )
        assert (
            client.get(receipts + search_id, headers=alice_headers).json()[
                "source"
            ]
            == "jira_console"
        )
        history_query = {
            "source": "jira_console",
            "service": "jira",
            "outcome": "success",
            "read_errors": True,
        }
        matching = client.get(
            history,
            headers=alice_headers,
            params=history_query,
        ).json()["items"]
        assert [
            (item["query_id"], item["status"], item["failed_reads"])
            for item in matching
        ] == [(jira_id, 200, 1)]
        bad_scope = {**history_query, "before": jira_id, "service": "oa"}
        assert (
            client.get(
                history,
                headers=alice_headers,
                params=bad_scope,
            ).status_code
            == 404
        )
        assert (
            client.get(
                history,
                headers=bob_headers,
                params={**history_query, "before": jira_id},
            ).status_code
            == 404
        )

        order = path + "/oa/work-orders/OA-1"
        order_response = client.get(order, headers=alice_headers)
        assert order_response.json()["version"] == 1
        oa_id = order_response.headers[QUERY_ID_HEADER]
        oa_receipt = client.get(receipts + oa_id, headers=alice_headers).json()
        assert oa_receipt["source"] == "oa_console" and oa_receipt[
            "reads"
        ] == [{"service": "oa", "status": 200}]
        assert "OA-1" not in json.dumps(oa_receipt)
        data = {
            "action": "COMPLETE",
            "expected_version": 1,
            "comment": "Reviewed",
            "request_key": str(uuid.uuid4()),
        }
        assert (
            client.post(
                order + "/decisions",
                headers=alice_headers,
                json=data,
            ).json()["code"]
            == "WRITE_APPROVAL_REQUIRED"
        )
        assert (
            client.get(
                path + "/oa/requests/" + data["request_key"],
                headers=alice_headers,
            ).json()["state"]
            == "APPROVED"
        )
        assert (
            client.post(
                order + "/decisions",
                headers=alice_headers,
                json=data,
            ).json()["outcome"]
            == "APPLIED"
        )
        assert order_payloads[0] == order_payloads[1]

        # The browser cannot inject the grant into any proxied route.
        assert (
            client.get(
                "/api/runtime-probe",
                headers={
                    **alice_headers,
                    TURN_HEADER: "forged",
                },
            ).status_code
            == 200
        )
        assert turn_headers[-1] is None
        assert (
            client.post(
                "/api/console/chat",
                headers={
                    **alice_headers,
                    TURN_HEADER: "forged",
                },
                json={},
            ).status_code
            == 200
        )
        assert turn_headers[-1] is None
        query_path = f"/api/{QUERY_PATH}"
        query = client.post(
            query_path,
            headers={
                **alice_headers,
                TURN_HEADER: "forged",
                QUERY_ID_HEADER: "spoofed",
            },
            json={"question": "confidential-query-marker"},
        )
        assert query.status_code == 200
        query_id = query.headers[QUERY_ID_HEADER]
        assert len(query_id) == 32
        turn = turn_headers[-1]
        assert turn and turn != "forged"
        assert (
            client.get("/api/hub/me", headers=_headers(turn)).status_code
            == 401
        )
        assert (
            client.post(
                TOOL_PATH + "/jira",
                headers=alice_headers,
                json={},
            ).status_code
            == 404
        )

        assert (
            client.post(query_path, headers=bob_headers, json={}).status_code
            == 200
        )
        state = client.app.state
        with monkeypatch.context() as disabled:
            disabled.setattr(
                state.auth_service,
                "refresh_session",
                lambda _: None,
            )
            rechecked = client.post(query_path, headers=alice_headers, json={})
            assert rechecked.status_code == 401
        timeout = client.post(
            query_path,
            headers=bob_headers,
            json={"question": "transport-timeout-fixture"},
        )
        assert timeout.status_code == 504
        records = {
            record.owner_user_id: record
            for record in state.runtime_service.registry.list()
        }
        alice_runtime = state.model_catalog.issue_token(
            records[alice["user_id"]],
        )
        bob_runtime = state.model_catalog.issue_token(records[bob["user_id"]])
        jira_query = {"project": "OPS", "issue": "OPS-1"}
        authorized = {**_headers(alice_runtime), TURN_HEADER: turn}
        with TestClient(state.model_listener.app) as internal:
            for denied in (
                _headers(alice_runtime),
                {
                    **_headers(bob_runtime),
                    TURN_HEADER: turn,
                },
                {**alice_headers, TURN_HEADER: turn},
            ):
                assert (
                    internal.post(
                        TOOL_PATH + "/jira",
                        headers=denied,
                        json=jira_query,
                    ).status_code
                    == 401
                )
            assert (
                internal.post(
                    TOOL_PATH + "/jira",
                    headers=authorized,
                    json=jira_query,
                ).json()["summary"]
                == "alice Jira issue"
            )
            assert (
                internal.post(
                    TOOL_PATH + "/jira",
                    headers=authorized,
                    json={
                        "project": "OPS",
                        "issue": "OPS-9",
                    },
                ).json()["code"]
                == "ASSET_UNAVAILABLE"
            )
            assert (
                internal.post(
                    TOOL_PATH + "/knowledge",
                    headers=authorized,
                    json={"question": "Purchase"},
                ).json()["results"][0]["chunks"][0]["content"]
                == "alice policy"
            )
            assert (
                internal.post(
                    TOOL_PATH + "/oa",
                    headers=authorized,
                    json={"order_id": "OA-1"},
                ).json()["status"]
                == "PENDING"
            )
            assert (
                internal.post(
                    TOOL_PATH + "/oa",
                    headers=authorized,
                    json={"order_id": "OA-1", "action": "COMPLETE"},
                ).status_code
                == 422
            )
            assert (
                internal.post(
                    TOOL_PATH + "/oa/decisions",
                    headers=authorized,
                    json=data,
                ).status_code
                == 404
            )
            claims = state.auth_service.read_token_payload(turn)
            assert claims is not None
            assert claims["jti"] == query_id
            old_turn = state.auth_service.sign_token_payload(
                {**claims, "purpose": "enterprise-chat-turn"},
            )
            assert (
                internal.post(
                    TOOL_PATH + "/jira",
                    headers={
                        **authorized,
                        TURN_HEADER: old_turn,
                    },
                    json=jira_query,
                ).status_code
                == 401
            )
            limited = state.auth_service.sign_token_payload(
                {**claims, "services": ["knowledge"]},
            )
            assert (
                internal.post(
                    TOOL_PATH + "/jira?service=knowledge",
                    headers={
                        **authorized,
                        TURN_HEADER: limited,
                    },
                    json=jira_query,
                ).status_code
                == 403
            )
            expired = state.auth_service.sign_token_payload(
                {**claims, "exp": int(time.time()) - 1},
            )
            assert (
                internal.post(
                    TOOL_PATH + "/jira",
                    headers={
                        **authorized,
                        TURN_HEADER: expired,
                    },
                    json=jira_query,
                ).status_code
                == 401
            )

        policy = f"/identity/v1/workloads/{grants['alice']}/policy"
        assert client.get(policy, headers=alice_headers).status_code == 401
        assert (
            client.get(policy, headers=_headers(secret)).json()["active"]
            is True
        )
        del identities[alice_identity.object_guid]
        time.sleep(0.3)
        assert client.get(policy, headers=_headers(secret)).json() == {
            "active": False,
        }
        assert (
            client.get(
                path + "/knowledge/bases",
                headers=alice_headers,
            ).status_code
            == 401
        )
        assert (
            client.post(
                path + "/knowledge/plan",
                headers=alice_headers,
                json={"question": "Handbook"},
            ).status_code
            == 401
        )
        assert (
            client.get(path + "/me/queries", headers=alice_headers).status_code
            == 401
        )
        assert (
            client.get(
                path + "/me/queries/" + query_id,
                headers=alice_headers,
            ).status_code
            == 401
        )
        with TestClient(state.model_listener.app) as internal:
            assert (
                internal.post(
                    TOOL_PATH + "/jira",
                    headers=authorized,
                    json=jira_query,
                ).status_code
                == 401
            )

        check_path = "/api/hub/admin/enterprise/check"
        assert client.post(check_path, headers=bob_headers).status_code == 403
        admin_identity = DirectoryIdentity(
            uuid.uuid4(),
            "admin@example.test",
            True,
        )
        identities[admin_identity.object_guid] = admin_identity
        admin = _headers(_ad_session(client, monkeypatch, admin_identity))
        administrator = client.get("/api/hub/me", headers=admin).json()
        admin_config = client.get(path, headers=admin).json()
        employees[administrator["user_id"]] = employees[
            admin_config["client_id"]
        ] = "admin"
        reader_probe = Mock()
        monkeypatch.setattr(
            "qwenpaw.hub.ad_auth.ActiveDirectory.probe_session_reader",
            reader_probe,
        )
        report = client.post(check_path, headers=admin)
        assert (
            report.status_code == 200
            and "no-store" in report.headers["Cache-Control"]
        )
        assert report.json()["checks"] == {
            "directory": {"status": "ready"},
            "knowledge": {"status": "ready", "base_count": 1},
            "jira": {
                "status": "ready",
                "visible_tools": ["get_jira_issue", "list_jira_issues"],
            },
            "oa": {"status": "rate_limited"},
        }
        reader_probe.assert_called_once_with()
        assert secret not in report.text and "KB_ADMIN" not in report.text
        assert len(order_payloads) == 2
        traffic_path = "/api/hub/admin/enterprise/traffic"
        assert client.get(traffic_path).status_code == 401
        assert client.get(traffic_path, headers=bob_headers).status_code == 403
        assert (
            client.get(
                traffic_path,
                headers=admin,
                params={"days": 31},
            ).status_code
            == 422
        )
        traffic = client.get(traffic_path, headers=admin, params={"days": 7})
        assert (
            traffic.status_code == 200
            and "no-store" in traffic.headers["Cache-Control"]
        )
        aggregates = traffic.json()
        assert (
            len(aggregates["days"]) == 7
            and aggregates["days"][-1]["date"] == date
        )
        assert aggregates["sources"]["oa_console"]["total"] == 1
        assert aggregates["sources"]["jira_console"]["failed"] >= 1
        assert aggregates["services"]["jira"]["failed"] >= 1
        for value in (
            "actor_username",
            "query_id",
            "OPS-9",
            "OA-1",
            "alice@example.test",
            secret,
        ):
            assert value not in traffic.text

        audit = client.get(
            "/api/hub/admin/audit",
            headers=admin,
            params={"q": query_id},
        )
        assert audit.status_code == 200
        assert "confidential-query-marker" not in audit.text
        assert (
            "OPS-9" not in audit.text and "alice Jira issue" not in audit.text
        )
        results = audit.json()["items"]
        assert all(event["correlation_id"] == query_id for event in results)
        assert sorted(
            (
                event["action"],
                event["detail"].get("service", ""),
                event["detail"]["status"],
            )
            for event in results
        ) == [
            ("enterprise.query", "", 200),
            ("enterprise.read", "jira", 200),
            ("enterprise.read", "jira", 403),
            ("enterprise.read", "knowledge", 200),
            ("enterprise.read", "oa", 200),
        ]

        diagnostic_path = "/api/hub/admin/enterprise/queries/"
        assert (
            client.get(
                diagnostic_path + query_id,
                headers=bob_headers,
            ).status_code
            == 403
        )
        report = client.get(diagnostic_path + query_id, headers=admin)
        assert (
            report.status_code == 200
            and "no-store" in report.headers["cache-control"]
        )
        diagnostic = report.json()
        assert diagnostic["query_id"] == query_id
        assert diagnostic["actor_username"] == alice["username"]
        assert (
            diagnostic["status"] == 200 and diagnostic["phase"] == "completed"
        )
        assert diagnostic["duration_ms"] >= 0
        assert [
            (read["service"], read["status"]) for read in diagnostic["reads"]
        ] == [
            ("jira", 200),
            ("jira", 403),
            ("knowledge", 200),
            ("oa", 200),
        ]
        assert all(read["duration_ms"] >= 0 for read in diagnostic["reads"])
        direct = client.get(diagnostic_path + jira_id, headers=admin).json()
        assert direct["source"] == "jira_console" and direct["status"] == 200
        assert (
            direct["reads"][0]["status"] == 403 and direct["duration_ms"] >= 0
        )
        for marker in (
            "confidential-query-marker",
            "OPS-9",
            "alice Jira issue",
            secret,
        ):
            assert marker not in report.text
        for response, phase in (
            (timeout, "forward"),
            (rechecked, "session_recheck"),
        ):
            failed = client.get(
                diagnostic_path + response.headers[QUERY_ID_HEADER],
                headers=admin,
            ).json()
            assert (
                failed["status"] == response.status_code
                and failed["phase"] == phase
            )
            assert failed["reads"] == []


def test_admin_can_check_without_enterprise_configuration(admin_client):
    from qwenpaw.enterprise_chat import QUERY_ID_HEADER, QUERY_PATH

    client, token = admin_client
    path = "/api/hub/admin/enterprise/check"
    assert client.post(path).status_code == 401
    response = client.post(path, headers=_headers(token))
    assert response.status_code == 200
    assert response.json()["query_enabled"] is False
    assert set(response.json()["checks"]) == {
        "directory",
        "knowledge",
        "jira",
        "oa",
    }
    assert all(
        check["status"] == "not_configured"
        for check in response.json()["checks"].values()
    )
    rejected = client.post(
        f"/api/{QUERY_PATH}",
        headers=_headers(token),
        json={},
    )
    assert rejected.status_code == 404
    trace = client.get(
        f"/api/hub/admin/enterprise/queries/{rejected.headers[QUERY_ID_HEADER]}",
        headers=_headers(token),
    ).json()
    assert trace["phase"] == "admission" and trace["status"] == 404
    assert trace["reads"] == []


def test_employee_query_receipts_are_private_and_survive_hub_restart(tmp_path):
    path = "/api/hub/enterprise/me/queries"
    own_id = uuid.uuid4().hex
    colleague_id = uuid.uuid4().hex
    with _client(tmp_path) as client:
        admin = _headers(_register(client, "owner"))
        alice, alice_token = _create_user(client, "alice")
        bob, bob_token = _create_user(client, "bob")
        store = client.app.state.operations
        for employee, query_id in ((alice, own_id), (bob, colleague_id)):
            for action, detail in (
                ("enterprise.query", {"status": 403}),
                ("enterprise.read", {"service": "jira", "status": 403}),
            ):
                store.record(
                    actor_user_id=employee.user_id,
                    actor_username=employee.username,
                    action=action,
                    resource_type="enterprise_query",
                    resource_id=query_id,
                    correlation_id=query_id,
                    outcome="failure",
                    detail={**detail, "other": "unexposed details"},
                )
        # Matching the query ID does not confer ownership of a nested read.
        store.record(
            actor_user_id=bob.user_id,
            actor_username=bob.username,
            action="enterprise.read",
            resource_type="enterprise_query",
            resource_id=own_id,
            correlation_id=own_id,
            detail={"service": "oa", "status": 200},
        )

    with _client(tmp_path) as restarted:
        assert restarted.get(path).status_code == 401
        assert (
            restarted.post("/api/hub/enterprise/me/check").status_code == 401
        )
        alice_headers = _headers(alice_token)
        listing = restarted.get(
            path,
            headers=alice_headers,
            params={"user_id": bob.user_id},
        )
        assert (
            listing.status_code == 200
            and "no-store" in listing.headers["Cache-Control"]
        )
        receipt = restarted.get(f"{path}/{own_id}", headers=alice_headers)
        assert (
            receipt.status_code == 200
            and "no-store" in receipt.headers["Cache-Control"]
        )
        own = listing.json()["items"]
        assert own == [
            {
                "query_id": own_id,
                "status": 403,
                "created_at": receipt.json()["created_at"],
            },
        ]
        assert receipt.json() == {
            **own[0],
            "reads": [{"service": "jira", "status": 403}],
        }
        assert (
            restarted.get(path, headers=_headers(bob_token)).json()["items"][
                0
            ]["query_id"]
            == colleague_id
        )
        missing = restarted.get(
            f"{path}/{uuid.uuid4().hex}",
            headers=alice_headers,
        )
        forbidden = restarted.get(
            f"{path}/{colleague_id}",
            headers=alice_headers,
        )
        assert forbidden.status_code == missing.status_code == 404
        assert forbidden.json() == missing.json()
        assert (
            restarted.get(f"{path}/{own_id}", headers=admin).status_code == 404
        )
        assert (
            restarted.get(f"{path}/invalid", headers=alice_headers).status_code
            == 422
        )

        diagnostics_path = "/api/hub/admin/enterprise/queries/"
        assert restarted.get(diagnostics_path + own_id).status_code == 401
        assert (
            restarted.get(
                diagnostics_path + own_id,
                headers=alice_headers,
            ).status_code
            == 403
        )
        assert (
            restarted.get(
                diagnostics_path + "invalid",
                headers=admin,
            ).status_code
            == 422
        )
        assert (
            restarted.get(
                diagnostics_path + uuid.uuid4().hex,
                headers=admin,
            ).status_code
            == 404
        )
        diagnostic = restarted.get(
            diagnostics_path + own_id,
            headers=admin,
        ).json()
        assert diagnostic == {
            **own[0],
            "actor_username": "alice",
            "phase": None,
            "duration_ms": None,
            "reads": [
                {
                    "service": "jira",
                    "status": 403,
                    "duration_ms": None,
                    "created_at": diagnostic["reads"][0]["created_at"],
                },
            ],
        }


def test_oa_request_survives_timeout_and_restart_without_cross_employee_execution(
    tmp_path,
    monkeypatch,
):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key_file = tmp_path / "issuer.pem"
    key_file.write_bytes(
        rsa.generate_private_key(
            public_exponent=65537,
            key_size=2048,
        ).private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )
    status_secret = tmp_path / "status"
    status_secret.write_text("s" * 48)
    config_file = tmp_path / "enterprise.json"
    config = {
        "issuer": "https://hub.example.test/identity",
        "instance": "work-orders",
        "signing_key_file": str(key_file),
        "workload_status_secret_file": str(status_secret),
        "oa_endpoint": "https://mcp.example.test/mcp/acme/oa/modern",
    }
    config_file.write_text(json.dumps(config))
    monkeypatch.setenv("QWENPAW_HUB_ENTERPRISE_CONFIG_FILE", str(config_file))
    payloads = {}
    states = {}
    executed = []
    reads = []
    read_failures = {}
    mismatched_assets = set()
    missed_submissions = set()
    submission_attempts = []
    withdrawal_attempts = []
    reconciliation_requests = {}
    reconciliation_attempts = []
    reconciliation_outcomes = {}
    timeline_reads = []
    timeline_events = [
        {
            "event": "SUBMITTED",
            "at": "2026-12-11T08:30:10.123456Z",
            "reviewer": "private-reviewer",
            "note": "private-review-note",
        },
    ]
    receipt = {"status": "COMPLETED", "outcome": "APPLIED"}

    def gateway(incoming):
        call = json.loads(incoming.content)
        if call["method"] == "resources/read":
            uri = call["params"]["uri"]
            request_key = uri.split("=")[1]
            reads.append(request_key)
            if request_key in read_failures:
                return httpx.Response(read_failures[request_key])
            if request_key not in payloads:
                return httpx.Response(403)
            data = {
                "tool": "process_oa_work_order",
                "asset": (
                    "OA-OTHER"
                    if request_key in mismatched_assets
                    else payloads[request_key]["asset_id"]
                ),
                "state": states[request_key],
            }
            data.update(
                id="55555555-5555-8555-8555-555555555555",
                expires_at="2026-12-11T10:30:12Z",
                reviewer="private-reviewer",
                reviewNote="private-review-note",
            )
            if data["state"] == "SUCCEEDED":
                data["receipt"] = receipt
            if data["state"] == "RECONCILED":
                data["reconciliation"] = reconciliation_outcomes[request_key]
            if request_key in reconciliation_requests:
                data["reconciliation_requested_at"] = reconciliation_requests[
                    request_key
                ]
            if uri.startswith("emp://write-requests/timeline?key="):
                timeline_reads.append(request_key)
                data["events"] = timeline_events
            result = {"contents": [{"text": json.dumps(data)}]}
        elif call["method"] == "io.enterprisemcp/writeRequests/submit":
            args = call["params"]["arguments"]
            key = args["request_key"]
            submission_attempts.append(args)
            if key in missed_submissions:
                missed_submissions.remove(key)
                raise httpx.ConnectTimeout(
                    "The approval did not reach the gateway",
                )
            assert payloads.setdefault(key, args) == args
            result = {
                "structuredContent": {
                    "id": "approval-1",
                    "tool": "process_oa_work_order",
                    "asset": args["asset_id"],
                    "state": states.setdefault(key, "PENDING"),
                },
            }
        elif call["method"] == "io.enterprisemcp/writeRequests/withdraw":
            params = call["params"]
            key = params["request_key"]
            assert set(params) == {"name", "request_key", "asset_id", "_meta"}
            assert params["name"] == "process_oa_work_order"
            assert params["asset_id"] == payloads[key]["asset_id"]
            withdrawal_attempts.append(key)
            if states[key] in {"PENDING", "APPROVED", "WITHDRAWN"}:
                states[key] = "WITHDRAWN"
                result = {
                    "structuredContent": {
                        "id": "approval-1",
                        "tool": "process_oa_work_order",
                        "asset": params["asset_id"],
                        "state": "WITHDRAWN",
                    },
                }
            else:
                result = {
                    "isError": True,
                    "structuredContent": {"code": "WRITE_WITHDRAWAL_CONFLICT"},
                }
        elif (
            call["method"]
            == "io.enterprisemcp/writeRequests/requestReconciliation"
        ):
            params = call["params"]
            key = params["request_key"]
            assert set(params) == {"name", "request_key", "asset_id", "_meta"}
            assert params["name"] == "process_oa_work_order"
            assert params["asset_id"] == payloads[key]["asset_id"]
            reconciliation_attempts.append(key)
            if states[key] == "UNKNOWN" or key in reconciliation_requests:
                requested_at = reconciliation_requests.setdefault(
                    key,
                    "2026-12-11T08:30:12Z",
                )
                result = {
                    "structuredContent": {
                        "id": "approval-1",
                        "tool": "process_oa_work_order",
                        "asset": params["asset_id"],
                        "state": states[key],
                        "reconciliation_requested_at": requested_at,
                        "note": "private note",
                    },
                }
            else:
                result = {
                    "isError": True,
                    "structuredContent": {
                        "code": "WRITE_RECONCILIATION_NOT_NEEDED",
                    },
                }
        elif (
            call["method"] == "tools/call"
            and call["params"]["name"] == "get_oa_work_order"
        ):
            result = {
                "structuredContent": {
                    "asset_id": call["params"]["arguments"]["asset_id"],
                    "status": "PENDING",
                    "version": 4,
                },
            }
        else:
            args = call["params"]["arguments"]
            request_key = args["request_key"]
            if request_key not in payloads:
                payloads[request_key] = args
                states[request_key] = "PENDING"
                raise httpx.ReadTimeout("Lost the first gateway response")
            assert args == payloads[request_key]
            assert states[request_key] == "APPROVED"
            states[request_key] = "SUCCEEDED"
            executed.append(request_key)
            result = {"structuredContent": receipt}
        return httpx.Response(
            200,
            json={"jsonrpc": "2.0", "id": call["id"], "result": result},
        )

    transport = httpx.MockTransport(gateway)
    collection = "/api/hub/enterprise/oa/requests"
    batches = f"{collection}/statuses"
    request_key = str(uuid.uuid4())
    detail = f"{collection}/{request_key}"
    command = {
        "order_id": "OA-42",
        "request_key": request_key,
        "action": "COMPLETE",
        "expected_version": 3,
        "comment": "Private approval instruction",
    }
    with _client(tmp_path, enterprise_transport=transport) as client:
        alice = _headers(_register(client, "alice"))
        _, token = _create_user(client, "bob")
        bob = _headers(token)
        assert (
            client.post(detail + "/resubmit", headers=alice).status_code == 404
        )
        assert (
            client.post(detail + "/withdraw", headers=alice).status_code == 404
        )
        assert (
            client.get(detail + "/timeline", headers=alice).status_code == 404
        )
        assert (
            client.post(
                detail + "/request-reconciliation",
                headers=alice,
            ).status_code
            == 404
        )
        assert (
            client.post(collection, headers=alice, json=command).status_code
            == 502
        )
        rows = client.get(collection, headers=alice).json()["items"]
        assert [row["request_key"] for row in rows] == [request_key]
        assert rows[0]["order_id"] == "OA-42"
        assert "comment" not in rows[0]
        assert client.get(collection, headers=bob).json()["items"] == []
        before = len(reads)
        foreign = client.post(
            batches,
            headers=bob,
            json={"request_keys": [request_key]},
        )
        assert foreign.json() == {
            "items": [{"request_key": request_key, "state": "UNAVAILABLE"}],
        }
        assert len(reads) == before
        current = client.post(
            batches,
            headers=alice,
            json={"request_keys": [request_key, request_key]},
        )
        assert current.status_code == 200
        assert "no-store" in current.headers["Cache-Control"]
        assert current.json() == {
            "items": [{"request_key": request_key, "state": "PENDING"}],
        }
        assert reads[before:] == [request_key]
        oversized = client.post(
            batches,
            headers=alice,
            json={"request_keys": [request_key] * 21},
        )
        assert oversized.status_code == 422
        assert client.post(detail + "/resume", headers=bob).status_code == 404
        assert (
            client.post(detail + "/resume", headers=alice).status_code == 409
        )
        states[request_key] = "UNKNOWN"
        assert (
            client.post(detail + "/resume", headers=alice).status_code == 409
        )
        assert executed == []
        states[request_key] = "APPROVED"
        changed = {**command, "comment": "Altered"}
        assert (
            client.post(collection, headers=alice, json=changed).status_code
            == 409
        )
        assert (
            client.post(collection, headers=alice, json=command).json()[
                "state"
            ]
            == "APPROVED"
        )
        assert executed == []
        older = client.get(
            collection,
            headers=alice,
            params={"limit": 1},
        ).json()
        assert older["next_cursor"] is None
        new_key = str(uuid.uuid4())
        assert (
            client.post(
                collection,
                headers=alice,
                json={**command, "request_key": new_key},
            ).status_code
            == 502
        )
        newer = client.get(
            collection,
            headers=alice,
            params={"limit": 1},
        ).json()
        assert [row["request_key"] for row in newer["items"]] == [new_key]
        assert newer["next_cursor"] == new_key
        page = client.get(
            collection,
            headers=alice,
            params={"before": new_key},
        ).json()
        assert [row["request_key"] for row in page["items"]] == [request_key]
        read_failures[new_key] = 502
        unknown = str(uuid.uuid4())
        before = len(reads)
        statuses = client.post(
            batches,
            headers=alice,
            json={"request_keys": [new_key, unknown, request_key]},
        )
        assert statuses.json() == {
            "items": [
                {"request_key": new_key, "state": "CHECK_FAILED"},
                {"request_key": unknown, "state": "UNAVAILABLE"},
                {"request_key": request_key, "state": "APPROVED"},
            ],
        }
        assert sorted(reads[before:]) == sorted([request_key, new_key])
        follow_up = f"{collection}/follow-up"
        newest = client.get(
            follow_up,
            headers=alice,
            params={"limit": 1, "order_id": "OA-42"},
        )
        assert "no-store" in newest.headers["Cache-Control"]
        assert newest.json()["next_cursor"] == new_key
        assert newest.json()["counts"]["unconfirmed"] == 1
        assert newest.json()["items"] == [
            {
                "request_key": new_key,
                "state": "CHECK_FAILED",
                "bucket": "unconfirmed",
            },
        ]
        prior = client.get(
            follow_up,
            headers=alice,
            params={"before": new_key, "order_id": "OA-42"},
        ).json()
        assert prior["items"][0]["request_key"] == request_key
        assert (
            prior["items"][0]["order_id"] == "OA-42"
            and prior["items"][0]["bucket"] == "ready"
        )
        assert (
            "expires_at" in prior["items"][0]
            and "deadline" in prior["items"][0]
        )
        assert "Private approval instruction" not in json.dumps(prior)
        before = len(reads)
        assert (
            client.get(
                follow_up,
                headers=bob,
                params={"before": new_key},
            ).status_code
            == 404
        )
        assert (
            client.get(
                follow_up,
                headers=alice,
                params={"before": new_key, "order_id": "OA-OTHER"},
            ).status_code
            == 404
        )
        assert client.get(follow_up, headers=bob).json()["items"] == []
        assert len(reads) == before and not executed
        read_failures.clear()
        mismatched_assets.add(new_key)
        states[new_key] = "APPROVED"
        mismatched = client.post(
            batches,
            headers=alice,
            json={"request_keys": [new_key]},
        )
        assert mismatched.json()["items"][0]["state"] == "CHECK_FAILED"
        mismatched_assets.clear()
        states[new_key] = "STALE"
        stale = client.post(
            batches,
            headers=alice,
            json={"request_keys": [new_key]},
        )
        assert stale.json()["items"] == [
            {"request_key": new_key, "state": "STALE"},
        ]
        assert (
            client.get(f"{collection}/{new_key}", headers=alice).json()[
                "state"
            ]
            == "STALE"
        )
        assert (
            client.post(
                f"{collection}/{new_key}/resume",
                headers=alice,
            ).status_code
            == 409
        )
        assert executed == []
    with closing(sqlite3.connect(tmp_path / "control.db")) as db:
        (ciphertext,) = db.execute(
            "SELECT encrypted_payload FROM hub_oa_requests WHERE request_key=?",
            (request_key,),
        ).fetchone()
        assert command["comment"].encode() not in ciphertext
        # Recreate the previous release's schema while retaining its data.
        db.execute("DROP INDEX idx_oa_requests_retry")
        db.execute("ALTER TABLE hub_oa_requests DROP COLUMN retry_of")
        db.commit()

    with _client(tmp_path, enterprise_transport=transport) as restarted:
        assert (
            restarted.post(detail + "/resume", headers=alice).json() == receipt
        )
        completed = restarted.post(detail + "/resume", headers=alice).json()
        assert (
            completed["state"] == "SUCCEEDED"
            and completed["receipt"] == receipt
        )
        assert executed == [request_key]
        completed_status = restarted.post(
            batches,
            headers=alice,
            json={"request_keys": [request_key]},
        )
        assert completed_status.json() == {
            "items": [{"request_key": request_key, "state": "SUCCEEDED"}],
        }

    config_file.write_text(
        json.dumps(
            {
                **config,
                "oa_endpoint": "https://mcp.example.test/mcp/acme/other-oa/modern",
                "oa_withdrawal_enabled": True,
                "oa_timeline_enabled": True,
            },
        ),
    )
    with _client(tmp_path, enterprise_transport=transport) as changed_service:
        assert (
            changed_service.get(collection, headers=alice).json()["items"]
            == []
        )
        before = len(reads)
        previous_status = changed_service.post(
            batches,
            headers=alice,
            json={"request_keys": [request_key]},
        )
        assert previous_status.json()["items"][0]["state"] == "UNAVAILABLE"
        assert len(reads) == before
        assert (
            changed_service.post(detail + "/resume", headers=alice).status_code
            == 404
        )
        assert (
            changed_service.post(
                detail + "/withdraw",
                headers=alice,
            ).status_code
            == 404
        )
        assert withdrawal_attempts == []
        assert (
            changed_service.get(
                detail + "/timeline",
                headers=alice,
            ).status_code
            == 404
        )
        assert timeline_reads == []

    config_file.write_text(
        json.dumps(
            {
                **config,
                "oa_submit_only_enabled": True,
                "oa_withdrawal_enabled": True,
                "oa_timeline_enabled": True,
                "oa_reconciliation_request_enabled": True,
            },
        ),
    )
    missed_key = str(uuid.uuid4())
    missed = {**command, "request_key": missed_key}
    missed_submissions.add(missed_key)
    missed_detail = f"{collection}/{missed_key}"
    resubmit = missed_detail + "/resubmit"
    with _client(tmp_path, enterprise_transport=transport) as enabled:
        assert (
            enabled.get("/api/hub/enterprise", headers=alice).json()[
                "oa_submit_only_enabled"
            ]
            is True
        )
        assert (
            enabled.post(collection, headers=alice, json=missed).status_code
            == 502
        )
        assert missed_key not in payloads
        assert enabled.get(missed_detail, headers=alice).status_code == 403
        assert enabled.post(resubmit, headers=bob).status_code == 404
        assert len(submission_attempts) == 1

    original = {**missed, "asset_id": missed["order_id"]}
    del original["order_id"]
    with _client(tmp_path, enterprise_transport=transport) as recovered:
        pending = recovered.post(
            resubmit,
            headers=alice,
            json={"comment": "replacement"},
        )
        assert pending.status_code == 200
        assert pending.headers["Cache-Control"] == "private, no-store"
        assert pending.json()["state"] == "PENDING"
        assert recovered.post(resubmit, headers=alice).json() == pending.json()
        states[missed_key] = "APPROVED"
        assert (
            recovered.post(resubmit, headers=alice).json()["state"]
            == "APPROVED"
        )
        assert executed == [request_key]
        assert submission_attempts == [original] * 4
        assert (
            recovered.post(missed_detail + "/resume", headers=alice).json()
            == receipt
        )
        assert executed == [request_key, missed_key]

        assert (
            recovered.post(
                missed_detail + "/withdraw",
                headers=alice,
            ).status_code
            == 409
        )
        candidate_key = str(uuid.uuid4())
        candidate = f"{collection}/{candidate_key}"
        created = recovered.post(
            collection,
            headers=alice,
            json={**command, "request_key": candidate_key},
        )
        assert created.json()["state"] == "PENDING"
        assert (
            recovered.post(
                candidate + "/withdraw",
                headers=bob,
            ).status_code
            == 404
        )
        assert withdrawal_attempts == [missed_key]
        withdrawn = recovered.post(
            candidate + "/withdraw",
            headers=alice,
            json={"asset_id": "OA-OTHER"},
        )
        assert (
            withdrawn.status_code == 200
            and "no-store" in withdrawn.headers["Cache-Control"]
        )
        assert (
            withdrawn.json()["state"] == "WITHDRAWN"
            and withdrawn.json()["asset"] == "OA-42"
        )
        assert (
            recovered.post(
                candidate + "/withdraw",
                headers=alice,
            ).json()
            == withdrawn.json()
        )
        batch = recovered.post(
            batches,
            headers=alice,
            json={"request_keys": [candidate_key]},
        )
        assert batch.json()["items"] == [
            {"request_key": candidate_key, "state": "WITHDRAWN"},
        ]
        assert (
            recovered.post(
                candidate + "/resume",
                headers=alice,
            ).status_code
            == 409
        )
        assert executed == [request_key, missed_key]
        timeline_url = candidate + "/timeline"
        assert recovered.get(timeline_url, headers=bob).status_code == 404
        assert timeline_reads == []
        result = recovered.get(timeline_url, headers=alice)
        assert result.status_code == 200
        assert "no-store" in result.headers["Cache-Control"]
        assert result.json() == {
            "events": [
                {"event": "SUBMITTED", "at": "2026-12-11T08:30:10.123456Z"},
            ],
        }
        assert timeline_reads == [candidate_key]
        mismatched_assets.add(candidate_key)
        assert recovered.get(timeline_url, headers=alice).status_code == 502
        mismatched_assets.clear()
        timeline_events[0]["at"] = "2026-12-11T08:30:10"
        assert recovered.get(timeline_url, headers=alice).status_code == 502
        assert executed == [request_key, missed_key]

        reconciliation_url = missed_detail + "/request-reconciliation"
        assert (
            recovered.post(reconciliation_url, headers=bob).status_code == 404
        )
        assert reconciliation_attempts == []
        assert (
            recovered.post(reconciliation_url, headers=alice).status_code
            == 409
        )
        # The business action happened, but the gateway could not confirm its reply.
        states[missed_key] = "UNKNOWN"
        requested = recovered.post(
            reconciliation_url,
            headers=alice,
            json={"asset_id": "OA-OTHER"},
        )
        assert requested.status_code == 200
        assert "no-store" in requested.headers["Cache-Control"]
        assert requested.json() == {
            "id": "approval-1",
            "state": "UNKNOWN",
            "reconciliation_requested_at": "2026-12-11T08:30:12Z",
            "reconciliation": None,
        }
        assert (
            recovered.post(reconciliation_url, headers=alice).json()
            == requested.json()
        )
        assert (
            recovered.get(missed_detail, headers=alice).json()[
                "reconciliation_requested_at"
            ]
            == requested.json()["reconciliation_requested_at"]
        )
        assert (
            recovered.post(
                missed_detail + "/resume",
                headers=alice,
            ).status_code
            == 409
        )
        assert executed == [request_key, missed_key]

        other_key = str(uuid.uuid4())
        other_order = {
            **command,
            "order_id": "OA-99",
            "request_key": other_key,
        }
        assert (
            recovered.post(
                collection,
                headers=alice,
                json=other_order,
            ).status_code
            == 200
        )
        reads_before = list(reads)
        query = {"order_id": "OA-42", "limit": 1}
        filtered = recovered.get(
            collection,
            headers=alice,
            params=query,
        ).json()
        assert [row["request_key"] for row in filtered["items"]] == [
            candidate_key,
        ]
        assert filtered["next_cursor"] == candidate_key
        next_page = recovered.get(
            collection,
            headers=alice,
            params={**query, "before": candidate_key},
        ).json()
        assert [row["request_key"] for row in next_page["items"]] == [
            missed_key,
        ]
        assert recovered.get(
            collection,
            headers=alice,
            params={**query, "before": other_key},
        ).json() == {"items": [], "next_cursor": None}
        assert recovered.get(collection, headers=bob, params=query).json() == {
            "items": [],
            "next_cursor": None,
        }
        assert (
            recovered.get(
                collection,
                headers=alice,
                params={"order_id": "OA/%"},
            ).status_code
            == 422
        )
        assert reads == reads_before

        child_key = str(uuid.uuid4())
        child = {
            **command,
            "request_key": child_key,
            "retry_of": missed_key,
            "expected_version": 4,
            "comment": "New OA approval",
        }
        assert (
            recovered.post(collection, headers=bob, json=child).status_code
            == 404
        )
        assert reads == reads_before
        assert (
            recovered.post(collection, headers=alice, json=child).status_code
            == 409
        )
        states[missed_key] = "RECONCILED"
        reconciliation_outcomes[missed_key] = "APPLIED"
        assert (
            recovered.post(collection, headers=alice, json=child).status_code
            == 409
        )
        reconciliation_outcomes[missed_key] = "NOT_APPLIED"
        for invalid_change in (
            {"order_id": "OA-99"},
            {"action": "RETURN"},
            {"expected_version": 3},
            {"request_key": missed_key},
        ):
            assert (
                recovered.post(
                    collection,
                    headers=alice,
                    json={**child, **invalid_change},
                ).status_code
                == 409
            )

        created = recovered.post(collection, headers=alice, json=child)
        assert created.status_code == 200
        assert created.json()["state"] == "PENDING"
        assert "retry_of" not in payloads[child_key]
        assert (
            recovered.post(collection, headers=alice, json=child).json()[
                "state"
            ]
            == "PENDING"
        )
        for invalid_change in (
            {"request_key": str(uuid.uuid4())},
            {"comment": "Changed content"},
        ):
            assert (
                recovered.post(
                    collection,
                    headers=alice,
                    json={**child, **invalid_change},
                ).status_code
                == 409
            )
        linked = recovered.get(
            collection,
            headers=alice,
            params={"order_id": "OA-42"},
        ).json()
        rows = {row["request_key"]: row for row in linked["items"]}
        assert rows[missed_key]["successor_key"] == child_key
        assert rows[child_key]["retry_of"] == missed_key
        assert "retry_of" not in rows[request_key]
        reads_before = list(reads)
        metadata_url = f"{collection}/{child_key}/metadata"
        metadata = recovered.get(metadata_url, headers=alice)
        assert metadata.json() == rows[child_key]
        assert "no-store" in metadata.headers["Cache-Control"]
        assert recovered.get(metadata_url, headers=bob).status_code == 404
        assert (
            recovered.get(
                f"{collection}/not-a-uuid/metadata",
                headers=alice,
            ).status_code
            == 422
        )
        assert reads == reads_before
        receipt_url = f"{collection}/{missed_key}/status-receipt"
        assert recovered.get(receipt_url, headers=bob).status_code == 404
        assert reads == reads_before
        exported = recovered.get(receipt_url, headers=alice)
        assert exported.status_code == 200
        assert "no-store" in exported.headers["Cache-Control"]
        assert (
            f"oa-status-{missed_key}.json"
            in exported.headers["Content-Disposition"]
        )
        data = exported.json()
        assert set(data) == {
            "request_key",
            "approval_id",
            "order_id",
            "action",
            "expected_version",
            "state",
            "observed_at",
            "expires_at",
            "reconciliation",
        }
        assert data["request_key"] == missed_key
        assert data["state"] == "RECONCILED"
        assert data["reconciliation"] == "NOT_APPLIED"
        assert "private-review" not in exported.text
        bundled_url = receipt_url + "?include_timeline=true"
        assert recovered.get(bundled_url, headers=bob).status_code == 404
        assert recovered.get(bundled_url, headers=alice).status_code == 502
        timeline_events[0]["at"] = "2026-12-11T08:30:10Z"
        bundled = recovered.get(bundled_url, headers=alice)
        assert bundled.json()["events"] == [
            {"event": "SUBMITTED", "at": "2026-12-11T08:30:10Z"},
        ]
        assert "private-review" not in bundled.text
        assert bundled.json()["approval_id"] == exported.json()["approval_id"]
        mismatched_assets.add(missed_key)
        assert recovered.get(receipt_url, headers=alice).status_code == 502
        mismatched_assets.clear()
        assert (
            recovered.post(
                f"{collection}/{child_key}/resume",
                headers=alice,
            ).status_code
            == 409
        )
        expired_link = {
            **other_order,
            "retry_of": other_key,
            "request_key": str(uuid.uuid4()),
            "expected_version": 4,
            "comment": "Reapply after expiry",
        }
        assert (
            recovered.post(
                collection,
                headers=alice,
                json=expired_link,
            ).status_code
            == 409
        )
        states[other_key] = "APPROVED"
        assert (
            recovered.post(
                collection,
                headers=alice,
                json=expired_link,
            ).status_code
            == 409
        )
        states[other_key] = "EXPIRED"
        deadline_query = {
            "request_keys": [other_key, missed_key],
            "include_deadline": True,
        }
        assert recovered.post(
            batches,
            headers=alice,
            json=deadline_query,
        ).json() == {
            "items": [
                {
                    "request_key": other_key,
                    "state": "EXPIRED",
                    "expires_at": "2026-12-11T10:30:12+00:00",
                },
                {"request_key": missed_key, "state": "RECONCILED"},
            ],
        }
        assert recovered.post(
            batches,
            headers=bob,
            json=deadline_query,
        ).json() == {
            "items": [
                {"request_key": other_key, "state": "UNAVAILABLE"},
                {"request_key": missed_key, "state": "UNAVAILABLE"},
            ],
        }
        assert (
            recovered.post(
                f"{collection}/{other_key}/resume",
                headers=alice,
            ).status_code
            == 409
        )
        assert (
            recovered.post(
                collection,
                headers=bob,
                json=expired_link,
            ).status_code
            == 404
        )
        retried = recovered.post(collection, headers=alice, json=expired_link)
        assert retried.json()["state"] == "PENDING"
        assert (
            recovered.get(
                f"{collection}/{other_key}/metadata",
                headers=alice,
            ).json()["successor_key"]
            == expired_link["request_key"]
        )
        assert executed == [request_key, missed_key]


def test_gitlab_read_grants_and_receipts_are_account_scoped(
    tmp_path,
    monkeypatch,
):
    import jwt
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    from qwenpaw.enterprise_chat import QUERY_ID_HEADER

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    key_file = tmp_path / "gitlab.pem"
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )
    secret = tmp_path / "gitlab.secret"
    secret.write_text("z" * 48)
    config = tmp_path / "gitlab-config.json"
    endpoint = "https://gateway.example.test/mcp/company/gitlab/modern"
    config.write_text(
        json.dumps(
            {
                "issuer": "https://hub.example.test/identity",
                "instance": "gitlab-smoke",
                "signing_key_file": str(key_file),
                "workload_status_secret_file": str(secret),
                "gitlab_endpoint": endpoint,
                "gitlab_browse_url": "https://git.example.test/gitlab/",
            },
        ),
    )
    monkeypatch.setenv("QWENPAW_HUB_ENTERPRISE_CONFIG_FILE", str(config))
    scopes = {}
    wrong_asset = False
    discovery_down = False

    def gateway(request):
        token = request.headers["Authorization"].removeprefix("Bearer ")
        claims = jwt.decode(
            token,
            key.public_key(),
            algorithms=["RS256"],
            audience=endpoint,
        )
        own_project = scopes[claims["client_id"]]
        call = json.loads(request.content)
        if call["method"] == "tools/list":
            if discovery_down:
                return httpx.Response(503)
            assert call["params"]["_meta"][
                "io.enterprisemcp/includeGitLabProjectGrants"
            ]
            result = {
                "tools": [
                    {
                        "name": "get_gitlab_project",
                        "_meta": {
                            "io.enterprisemcp/invocationGranted": True,
                            "io.enterprisemcp/gitlabProjectGrants": [
                                own_project,
                                "0001",
                                "..",
                            ],
                        },
                    },
                ],
            }
        else:
            arguments = call["params"]["arguments"]
            if arguments["asset_id"] != own_project:
                data = {"code": "ASSET_UNAVAILABLE"}
            elif call["params"]["name"] == "get_gitlab_project":
                data = {
                    "asset_id": own_project if not wrong_asset else "999",
                    "path": "department/project",
                    "name": "Shared project",
                    "default_branch": "main",
                    "archived": False,
                    "private": "do not expose",
                }
            elif call["params"]["name"] == "list_gitlab_pipelines":
                data = {
                    "asset_id": own_project,
                    "page": arguments["page"],
                    "has_more": False,
                    "pipelines": [
                        {
                            "id": "111",
                            "status": arguments["status"],
                            "ref": arguments["ref"],
                            "updated_at": "2026-12-12T06:30:00Z",
                            "variables": "private",
                        },
                    ],
                }
            elif call["params"]["name"] == "get_gitlab_merge_request":
                data = {
                    "asset_id": own_project,
                    "iid": arguments["iid"],
                    "title": "Review",
                    "state": "opened",
                    "updated_at": "2026-12-12T06:30:00Z",
                    "source_branch": "feature/a",
                    "target_branch": "main",
                    "draft": True,
                    "diff": "private diff",
                }
            else:
                assert call["params"]["name"] == "list_gitlab_merge_requests"
                data = {
                    "asset_id": own_project,
                    "page": arguments["page"],
                    "has_more": False,
                    "merge_requests": [
                        {
                            "iid": "5",
                            "state": arguments["state"],
                            "title": "Review",
                            "updated_at": "2026-12-12T06:30:00Z",
                        },
                    ],
                }
            result = {"structuredContent": data}
        return httpx.Response(
            200,
            json={"jsonrpc": "2.0", "id": call["id"], "result": result},
        )

    with _client(
        tmp_path,
        enterprise_transport=httpx.MockTransport(gateway),
    ) as client:
        alice = _headers(_register(client, "alice"))
        _, bob_token = _create_user(client, "bob")
        bob = _headers(bob_token)
        root = "/api/hub/enterprise"
        for headers, private_project in ((alice, "101"), (bob, "202")):
            settings = client.get(root, headers=headers).json()
            assert settings["gitlab"] and settings[
                "gitlab_browse_url"
            ].endswith("/gitlab")
            scopes[settings["client_id"]] = private_project
        grants = root + "/gitlab/projects"
        flags = {
            "summary": True,
            "merge_requests": False,
            "merge_detail": False,
            "pipelines": False,
        }
        assert client.get(grants, headers=alice).json() == [
            {"project_id": "101", **flags},
        ]
        assert client.get(grants, headers=bob).json() == [
            {"project_id": "202", **flags},
        ]
        result = client.get(grants + "/101", headers=alice)
        assert (
            "no-store" in result.headers["Cache-Control"]
            and "private" not in result.json()
        )
        receipt_route = root + "/me/queries/" + result.headers[QUERY_ID_HEADER]
        assert client.get(receipt_route, headers=alice).json()["reads"] == [
            {"service": "gitlab", "status": 200},
        ]
        assert client.get(receipt_route, headers=bob).status_code == 404
        assert client.get(grants + "/101", headers=bob).status_code == 403
        assert client.get(grants + "/00101", headers=alice).status_code == 422
        pages = root + "/gitlab/merge-requests"
        query = {"project": "101", "page": 2, "state": "merged"}
        assert (
            client.post(pages, headers=alice, json=query).json()[
                "merge_requests"
            ][0]["state"]
            == "merged"
        )
        assert (
            client.post(
                pages,
                headers=alice,
                json={**query, "page": 101},
            ).status_code
            == 422
        )
        assert (
            client.post(
                pages,
                headers=alice,
                json={**query, "token": "not accepted"},
            ).status_code
            == 422
        )
        detail = client.get(grants + "/101/merge-requests/5", headers=alice)
        assert (
            detail.json()["source_branch"] == "feature/a"
            and detail.json()["draft"]
        )
        assert "private diff" not in detail.text
        pipelines = root + "/gitlab/pipelines"
        pipeline = client.post(
            pipelines,
            headers=alice,
            json={"project": "101", "status": "failed", "ref": "main"},
        )
        assert (
            pipeline.status_code == 200
            and pipeline.json()["pipelines"][0]["status"] == "failed"
        )
        assert "variables" not in pipeline.text
        assert (
            client.post(
                pipelines,
                headers=alice,
                json={"project": "101", "ref": "../"},
            ).status_code
            == 422
        )
        store = root + "/gitlab/favorites"
        for _ in range(2):
            assert client.put(store + "/101", headers=alice).status_code == 204
        assert client.put(store + "/101", headers=bob).status_code == 403
        assert client.get(store, headers=bob).json() == {"items": []}
        saved = client.get(store, headers=alice).json()["items"]
        assert len(saved) == 1 and set(saved[0]) == {
            "project_id",
            "created_at",
            "status",
        }
        discovery_down = True
        assert client.get(store, headers=alice).json()["items"] == [
            {**saved[0], "status": "unconfirmed"},
        ]
        discovery_down = False
        assert client.post(store + "/101/open", headers=alice).json() == {
            "project_id": "101",
            **flags,
        }
        assert client.post(store + "/101/open", headers=bob).status_code == 404
        assert client.delete(store + "/101", headers=bob).status_code == 404
        assert client.delete(store + "/101", headers=alice).status_code == 204
        assert client.get(store, headers=alice).json() == {"items": []}
        export = root + "/me/query-receipts/export"
        ids = [
            detail.headers[QUERY_ID_HEADER],
            pipeline.headers[QUERY_ID_HEADER],
        ]
        attachment = client.post(
            export,
            headers=alice,
            json={"query_ids": [*ids, ids[0]]},
        )
        assert (
            attachment.status_code == 200
            and "no-store" in attachment.headers["Cache-Control"]
        )
        assert "attachment" in attachment.headers["Content-Disposition"]
        assert attachment.json()["format"] == "qwenpaw.enterprise.receipts.v1"
        assert [row["query_id"] for row in attachment.json()["items"]] == ids
        assert (
            "feature/a" not in attachment.text
            and "actor_username" not in attachment.text
        )
        foreign = client.get(grants + "/202", headers=bob).headers[
            QUERY_ID_HEADER
        ]
        assert (
            client.post(
                export,
                headers=alice,
                json={"query_ids": [ids[0], foreign]},
            ).status_code
            == 404
        )
        assert (
            client.post(
                export,
                headers=alice,
                json={"query_ids": [ids[0]] * 11},
            ).status_code
            == 422
        )
        assert (
            client.post(
                export,
                headers=alice,
                json={"query_ids": []},
            ).status_code
            == 422
        )
        wrong_asset = True
        assert client.get(grants + "/101", headers=alice).status_code == 502
        filters = {
            "source": "gitlab_console",
            "service": "gitlab",
            "read_errors": True,
        }
        history = client.get(
            root + "/me/query-history",
            headers=alice,
            params=filters,
        ).json()
        assert [
            (row["status"], row["failed_reads"]) for row in history["items"]
        ] == [(502, 1)]


def test_gitlab_favorite_limit_and_service_scope(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    from fastapi import HTTPException

    from qwenpaw.hub.employee_preferences import GitLabFavoriteStore

    with _client(tmp_path) as client:
        headers = _headers(_register(client, "alice"))
        owner = client.get("/api/hub/me", headers=headers).json()["user_id"]

    store = GitLabFavoriteStore(tmp_path / "control.db", "first")
    other = GitLabFavoriteStore(tmp_path / "control.db", "second")
    for project in range(1, 50):
        store.save(owner, str(project))

    before = store.list(owner)
    store.save(owner, "1")
    assert store.list(owner) == before
    assert other.list(owner) == []

    def add(project):
        try:
            store.save(owner, project)
        except HTTPException as error:
            return error.status_code
        return 204

    with ThreadPoolExecutor(max_workers=2) as executor:
        codes = list(executor.map(add, ("50", "51")))
    assert sorted(codes) == [204, 409]
    assert len(store.list(owner)) == 50
    other.save(owner, "51")
    assert [row["project_id"] for row in other.list(owner)] == ["51"]


def test_enterprise_support_case_lifecycle_linking_and_privacy(tmp_path):
    root = "/api/hub/enterprise/me/support-cases"
    inbox = "/api/hub/admin/enterprise/support-cases"
    with _client(tmp_path) as client:
        admin = _headers(_register(client, "support-owner"))
        alice, token = _create_user(client, "alice")
        employee = _headers(token)
        bob, token = _create_user(client, "bob")
        outsider = _headers(token)
        operations = client.app.state.operations
        own_query = uuid.uuid4().hex
        other_query = uuid.uuid4().hex
        for user, query in ((alice, own_query), (bob, other_query)):
            for action, detail in (
                (
                    "enterprise.query",
                    {
                        "status": 200,
                        "source": "gitlab_console",
                        "private": "secret work order",
                    },
                ),
                ("enterprise.read", {"service": "gitlab", "status": 403}),
            ):
                operations.record(
                    actor_user_id=user.user_id,
                    actor_username=user.username,
                    action=action,
                    resource_type="enterprise_query",
                    resource_id=query,
                    detail=detail,
                )
        key = str(uuid.uuid4())
        body = {
            "case_id": key,
            "query_id": own_query,
            "service": "gitlab",
            "reason": "access",
        }
        assert client.post(root, json=body).status_code == 401
        assert (
            client.post(
                root,
                headers=employee,
                json={**body, "query_id": other_query},
            ).status_code
            == 404
        )
        assert (
            client.post(
                root,
                headers=employee,
                json={**body, "service": "jira"},
            ).status_code
            == 422
        )
        assert (
            client.post(
                root,
                headers=employee,
                json={**body, "comment": "private"},
            ).status_code
            == 422
        )
        created = client.post(root, headers=employee, json=body)
        assert created.status_code == 201 and created.headers[
            "Location"
        ].endswith(key)
        assert "no-store" in created.headers["Cache-Control"]
        assert (
            created.json()["revision"] == 1
            and created.json()["state"] == "open"
        )
        assert (
            client.post(root, headers=employee, json=body).json()
            == created.json()
        )
        assert (
            client.post(
                root,
                headers=employee,
                json={**body, "reason": "other"},
            ).status_code
            == 409
        )
        assert (
            client.post(root, headers=outsider, json=body).status_code == 404
        )
        assert client.get(f"{root}/{key}", headers=outsider).status_code == 404
        assert (
            client.get(f"{root}/{key}/download", headers=outsider).status_code
            == 404
        )
        assert client.get(inbox, headers=employee).status_code == 403
        assert (
            client.get(f"{inbox}/{key}/receipt", headers=employee).status_code
            == 403
        )
        attached = client.get(f"{inbox}/{key}/receipt", headers=admin).json()
        assert attached["query_id"] == own_query and attached["reads"] == [
            {"service": "gitlab", "status": 403},
        ]
        assert "private" not in attached and "actor_username" not in attached

        def action(base, headers, revision, name, **values):
            return client.post(
                f"{base}/{key}/transition",
                headers=headers,
                json={"action": name, "revision": revision, **values},
            )

        assert (
            action(
                root,
                employee,
                1,
                "resolve",
                resolution="closed",
            ).status_code
            == 422
        )
        assert (
            action(inbox, admin, 1, "resolve", resolution="closed").status_code
            == 409
        )
        assert action(inbox, admin, 1, "claim").json()["assigned_to_me"]
        assert action(inbox, admin, 1, "claim").status_code == 409
        assert (
            client.get(
                inbox,
                headers=admin,
                params={"assignment": "mine"},
            ).json()["items"][0]["case_id"]
            == key
        )
        assert action(inbox, admin, 2, "release").json()["state"] == "open"
        assert action(inbox, admin, 3, "claim").status_code == 200
        assert action(inbox, admin, 4, "resolve").status_code == 422
        assert (
            action(inbox, admin, 4, "resolve", resolution="restored").json()[
                "resolution"
            ]
            == "restored"
        )
        assert action(root, employee, 5, "reopen").json()["state"] == "open"
        assert (
            action(root, employee, 6, "withdraw").json()["state"]
            == "withdrawn"
        )
        assert action(root, employee, 7, "reopen").status_code == 409

        bundle = client.get(f"{root}/{key}/download", headers=employee)
        assert (
            "attachment" in bundle.headers["Content-Disposition"]
            and "no-store" in bundle.headers["Cache-Control"]
        )
        state = bundle.json()["case"]
        assert [row["revision"] for row in state["events"]] == list(
            range(1, 8),
        )
        assert [row["action"] for row in state["events"]] == [
            "create",
            "claim",
            "release",
            "claim",
            "resolve",
            "reopen",
            "withdraw",
        ]
        assert state["resolution"] is None and state["revision"] == 7
        assert (
            "owner_username" not in bundle.text
            and "assignee_user_id" not in bundle.text
            and "secret work order" not in bundle.text
        )

        filters = {
            "state": "open",
            "reason": "other",
            "service": "oa",
            "limit": 1,
        }
        for _ in range(2):
            assert (
                client.post(
                    root,
                    headers=employee,
                    json={
                        "case_id": str(uuid.uuid4()),
                        "service": "oa",
                        "reason": "other",
                    },
                ).status_code
                == 201
            )
        newer = client.get(root, headers=employee, params=filters).json()
        assert len(newer["items"]) == 1 and newer["next_before"]
        cursor = newer["next_before"]
        assert (
            len(
                client.get(
                    root,
                    headers=employee,
                    params={**filters, "before": cursor},
                ).json()["items"],
            )
            == 1
        )
        assert (
            client.get(
                root,
                headers=outsider,
                params={**filters, "before": cursor},
            ).status_code
            == 404
        )
        assert (
            client.get(
                root,
                headers=employee,
                params={**filters, "before": cursor, "state": "resolved"},
            ).status_code
            == 404
        )
        assert (
            client.get(
                root,
                headers=employee,
                params={"since": "2026-12-12", "until": "2026-12-11"},
            ).status_code
            == 422
        )
        report = client.get(inbox + "/summary/download", headers=admin).json()
        assert (
            report["format"] == "qwenpaw.enterprise.support-summary.v1"
            and report["total"] == 3
        )
        assert (
            report["by_state"]["withdrawn"] == 1
            and report["attention"]["unassigned_active"] == 2
        )
        assert report["mean_resolution_minutes"] is None
        assert key not in json.dumps(report) and "alice" not in json.dumps(
            report,
        )

        utc_day = created.json()["created_at"][:10]
        same_day = client.get(
            root,
            headers=employee,
            params={"since": utc_day, "until": utc_day},
        )
        assert key in {row["case_id"] for row in same_day.json()["items"]}
        assert (
            client.get(
                root,
                headers=employee,
                params={"limit": 51},
            ).status_code
            == 422
        )
        for _ in range(18):
            assert (
                client.post(
                    root,
                    headers=employee,
                    json={
                        "case_id": str(uuid.uuid4()),
                        "service": "general",
                        "reason": "other",
                    },
                ).status_code
                == 201
            )
        new_case = {
            "case_id": str(uuid.uuid4()),
            "service": "general",
            "reason": "other",
        }
        assert (
            client.post(root, headers=employee, json=new_case).status_code
            == 409
        )
        assert (
            client.post(root, headers=outsider, json=new_case).status_code
            == 201
        )

    with _client(tmp_path) as restarted:
        assert (
            restarted.get(f"{root}/{key}", headers=employee).json()["revision"]
            == 7
        )


def test_enterprise_access_snapshots_keep_two_safe_employee_reports(
    tmp_path,
    monkeypatch,
):
    from qwenpaw.hub import enterprise_operations

    reports = iter(
        [
            {
                "checked_at": "2026-12-12T07:00:00+00:00",
                "checks": {
                    "jira": {
                        "status": "ready",
                        "visible_tools": ["private-tool"],
                    },
                    "knowledge": {"status": "ready", "base_count": 1},
                },
            },
            {
                "checked_at": "2026-12-12T08:00:00+00:00",
                "checks": {
                    "jira": {"status": "access_denied"},
                    "knowledge": {"status": "ready", "base_count": 2},
                },
            },
            {
                "checked_at": "2026-12-12T09:00:00+00:00",
                "checks": {
                    "jira": {"status": "access_denied"},
                    "gitlab": {"status": "partial", "project_count": 3},
                },
            },
        ],
    )

    async def check(_, __):
        return next(reports)

    monkeypatch.setattr(enterprise_operations, "check_employee_access", check)
    route = "/api/hub/enterprise/me/check-snapshots"
    with _client(tmp_path) as client:
        alice = _headers(_register(client, "alice"))
        _, token = _create_user(client, "bob")
        bob = _headers(token)
        empty = {"current": None, "previous": None, "changes": []}
        assert client.get(route, headers=alice).json() == empty
        first = client.post(route, headers=alice)
        assert (
            "no-store" in first.headers["Cache-Control"]
            and "private-tool" not in first.text
        )
        assert first.json()["previous"] is None
        next_report = client.post(route, headers=alice).json()
        assert next_report["changes"] == [
            {
                "service": "knowledge",
                "before": {"status": "ready", "count": 1},
                "after": {"status": "ready", "count": 2},
            },
            {
                "service": "jira",
                "before": {"status": "ready"},
                "after": {"status": "access_denied"},
            },
        ]
        third = client.post(route, headers=alice).json()
        assert third["previous"] == next_report["current"]
        assert [row["service"] for row in third["changes"]] == [
            "knowledge",
            "gitlab",
        ]
        assert client.get(route, headers=bob).json() == empty
        assert client.delete(route, headers=bob).status_code == 204
        assert client.get(route, headers=alice).json() == third
        with closing(sqlite3.connect(tmp_path / "control.db")) as db:
            assert (
                db.execute(
                    "SELECT COUNT(*) FROM hub_enterprise_check_snapshots",
                ).fetchone()[0]
                == 2
            )
        assert client.delete(route, headers=alice).status_code == 204
        assert client.get(route, headers=alice).json() == empty


def test_support_case_atomic_claim_and_disabled_handler_reassignment(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from datetime import datetime, timedelta, timezone

    from fastapi import HTTPException

    from qwenpaw.hub.support_cases import (
        AdminCaseUpdate,
        NewSupportCase,
        SupportCaseStore,
    )

    with _client(tmp_path) as client:
        auth = client.app.state.auth_service
        owner = auth.create_user(
            username="caller",
            password="support-test-pass",
        )
        admin_one = auth.create_user(
            username="handler1",
            password="support-test-pass",
            role="admin",
        )
        admin_two = auth.create_user(
            username="handler2",
            password="support-test-pass",
            role="admin",
        )
        store = SupportCaseStore(tmp_path / "control.db")
        key = uuid.uuid4()
        store.create(
            owner.user_id,
            NewSupportCase(case_id=key, service="jira", reason="access"),
        )

        def claim(admin):
            try:
                store.update(
                    admin.user_id,
                    str(key),
                    AdminCaseUpdate(action="claim", revision=1),
                )
            except HTTPException as exc:
                return exc.status_code
            return 200

        with ThreadPoolExecutor(max_workers=2) as executor:
            statuses = list(executor.map(claim, [admin_one, admin_two]))
        assert sorted(statuses) == [200, 409]
        winner, standby = (
            (admin_one, admin_two)
            if statuses[0] == 200
            else (admin_two, admin_one)
        )
        with pytest.raises(HTTPException) as error:
            store.update(
                standby.user_id,
                str(key),
                AdminCaseUpdate(
                    action="resolve",
                    revision=2,
                    resolution="restored",
                ),
            )
        assert error.value.status_code == 409
        auth.update_user(winner.user_id, disabled=True)
        now = datetime.now(timezone.utc)
        detail = store.detail(standby.user_id, str(key), admin=True)
        assert detail["assignee_username"] is None
        assert store.report(7, now)["attention"]["unassigned_active"] == 1
        with closing(sqlite3.connect(tmp_path / "control.db")) as db, db:
            db.execute(
                "UPDATE hub_support_cases SET created_at = ? WHERE case_id = ?",
                ((now - timedelta(hours=72)).isoformat(), str(key)),
            )
        assert store.report(7, now)["attention"] == {
            "unassigned_active": 1,
            "active_at_least_24h": 1,
            "active_at_least_72h": 1,
        }
        assert store.report(1, now)["total"] == 0
        assert store.update(
            standby.user_id,
            str(key),
            AdminCaseUpdate(action="claim", revision=2),
        )["assigned_to_me"]
        store.update(
            standby.user_id,
            str(key),
            AdminCaseUpdate(
                action="resolve",
                revision=3,
                resolution="restored",
            ),
        )
        report = store.report(7, datetime.now(timezone.utc))
        assert report["mean_resolution_minutes"] == 72 * 60
        assert (
            report["by_service"]["jira"] == report["by_reason"]["access"] == 1
        )
        assert sum(report["attention"].values()) == 0
        assert (
            len(report["days"]) == 7
            and sum(day["total"] for day in report["days"]) == 1
        )


def test_support_followup_handoff_and_inboxes(tmp_path):
    cases = "/api/hub/enterprise/me/support-cases"
    queue = "/api/hub/admin/enterprise/support-cases"
    inbox = "/api/hub/enterprise/me/support-inbox"
    admin_inbox = "/api/hub/admin/enterprise/support-inbox"
    key = str(uuid.uuid4())

    with _client(tmp_path) as client:
        operator = _headers(_register(client, "support-primary"))
        _, alice_token = _create_user(client, "alice")
        bob, bob_token = _create_user(client, "bob")
        alice, outsider = _headers(alice_token), _headers(bob_token)
        auth = client.app.state.auth_service
        secondary = auth.create_user(
            username="support-secondary",
            password="safe-password",
            role="admin",
        )
        _, secondary_token = auth.authenticate(
            "support-secondary",
            "safe-password",
        )
        recipient = _headers(secondary_token)

        def change(base, headers, revision, action, **fields):
            return client.post(
                f"{base}/{key}/transition",
                headers=headers,
                json={"action": action, "revision": revision, **fields},
            )

        assert client.get(inbox).status_code == 401
        assert client.get(admin_inbox, headers=alice).status_code == 403
        assert (
            client.get(queue + "/assignees", headers=alice).status_code == 403
        )
        assert client.get(
            queue + "/assignees",
            headers=operator,
            params={"q": "SECONDARY"},
        ).json() == {
            "items": [
                {
                    "user_id": secondary.user_id,
                    "username": "support-secondary",
                },
            ],
        }
        assert client.get(
            queue + "/assignees",
            headers=operator,
            params={"q": "%"},
        ).json() == {"items": []}
        assert (
            client.post(
                cases,
                headers=alice,
                json={"case_id": key, "service": "jira", "reason": "access"},
            ).status_code
            == 201
        )
        assert (
            client.get(f"{cases}/{key}", headers=alice).json()["followup"]
            is None
        )
        assert change(queue, operator, 1, "claim").status_code == 200
        assert (
            change(
                queue,
                operator,
                2,
                "request_followup",
                prompt="bad",
            ).status_code
            == 422
        )
        assert change(
            queue,
            operator,
            2,
            "request_followup",
            prompt="retry_query",
        ).json()["needs_reply"]
        assert (
            change(
                queue,
                operator,
                3,
                "request_followup",
                prompt="check_access",
            ).status_code
            == 409
        )
        assert (
            change(
                cases,
                outsider,
                3,
                "answer_followup",
                answer="confirmed",
            ).status_code
            == 404
        )
        assert (
            change(
                queue,
                recipient,
                3,
                "handoff",
                assignee_id=secondary.user_id,
            ).status_code
            == 409
        )
        assert (
            change(
                queue,
                operator,
                3,
                "handoff",
                assignee_id=bob.user_id,
            ).status_code
            == 422
        )
        assert (
            change(
                queue,
                operator,
                2,
                "handoff",
                assignee_id=secondary.user_id,
            ).status_code
            == 409
        )
        auth.update_user(secondary.user_id, disabled=True)
        assert (
            change(
                queue,
                operator,
                3,
                "handoff",
                assignee_id=secondary.user_id,
            ).status_code
            == 422
        )
        auth.update_user(secondary.user_id, disabled=False)
        _, refreshed_secondary = auth.authenticate(
            "support-secondary",
            "safe-password",
        )
        recipient = _headers(refreshed_secondary)
        assert (
            change(
                queue,
                operator,
                3,
                "handoff",
                assignee_id=secondary.user_id,
            ).status_code
            == 200
        )
        assert (
            change(
                queue,
                operator,
                4,
                "resolve",
                resolution="restored",
            ).status_code
            == 409
        )
        assert (
            change(
                cases,
                alice,
                3,
                "answer_followup",
                answer="still_affected",
            ).status_code
            == 409
        )
        assert (
            client.get(
                cases,
                headers=alice,
                params={"needs_reply": True},
            ).json()["items"][0]["case_id"]
            == key
        )
        assert (
            client.get(
                queue,
                headers=recipient,
                params={"assignment": "mine", "needs_reply": True},
            ).json()["items"][0]["case_id"]
            == key
        )
        assert (
            client.get(
                cases,
                headers=alice,
                params={"needs_reply": False},
            ).json()["items"]
            == []
        )
        assert (
            change(
                cases,
                alice,
                4,
                "answer_followup",
                answer="still_affected",
            ).status_code
            == 200
        )
        assert (
            change(
                cases,
                alice,
                5,
                "answer_followup",
                answer="confirmed",
            ).status_code
            == 409
        )
        assert (
            client.get(f"{cases}/{key}", headers=alice).json()["followup"][
                "status"
            ]
            == "answered"
        )
        assert (
            client.get(
                cases,
                headers=alice,
                params={"needs_reply": True},
            ).json()["items"]
            == []
        )
        assert (
            change(
                queue,
                recipient,
                5,
                "request_followup",
                prompt="check_access",
            ).status_code
            == 200
        )
        assert (
            change(queue, recipient, 6, "cancel_followup").status_code == 200
        )
        assert (
            client.get(f"{cases}/{key}", headers=alice).json()["followup"][
                "status"
            ]
            == "closed"
        )
        assert (
            change(
                queue,
                recipient,
                7,
                "request_followup",
                prompt="confirm_restored",
            ).status_code
            == 200
        )
        assert (
            change(
                queue,
                recipient,
                8,
                "resolve",
                resolution="restored",
            ).status_code
            == 200
        )
        assert (
            change(
                cases,
                alice,
                9,
                "answer_followup",
                answer="confirmed",
            ).status_code
            == 409
        )

        page = client.get(
            inbox,
            headers=alice,
            params={"limit": 2, "unread_only": True},
        )
        assert page.headers["Cache-Control"] == "private, no-store"
        first = page.json()
        assert first["unread"] == 7
        assert [row["action"] for row in first["items"]] == [
            "resolve",
            "request_followup",
        ]
        new_ids = [row["notification_id"] for row in first["items"]]
        administrator_items = client.get(
            admin_inbox,
            headers=recipient,
        ).json()["items"]
        assert [row["action"] for row in administrator_items] == [
            "answer_followup",
            "handoff",
        ]
        assert client.get(admin_inbox, headers=operator).json()["items"] == []
        hidden = administrator_items[0]["notification_id"]
        assert (
            client.get(
                inbox,
                headers=alice,
                params={"before": hidden},
            ).status_code
            == 404
        )
        assert (
            client.post(
                inbox + "/read",
                headers=alice,
                json={"ids": [new_ids[0], hidden]},
            ).status_code
            == 404
        )
        assert (
            client.post(
                inbox + "/read",
                headers=outsider,
                json={"ids": new_ids},
            ).status_code
            == 404
        )
        assert (
            client.post(
                inbox + "/read",
                headers=alice,
                json={"ids": [str(new_ids[0])]},
            ).status_code
            == 422
        )
        assert (
            client.post(
                inbox + "/read",
                headers=alice,
                json={"ids": []},
            ).status_code
            == 422
        )
        assert client.post(
            inbox + "/read",
            headers=alice,
            json={"ids": new_ids + new_ids},
        ).json() == {
            "updated": 2,
            "unread": 5,
        }
        assert client.post(
            inbox + "/read",
            headers=alice,
            json={"ids": new_ids},
        ).json() == {"updated": 0, "unread": 5}
        older = client.get(
            inbox,
            headers=alice,
            params={"before": first["next_before"], "unread_only": True},
        ).json()
        assert older["unread"] == 5 and len(older["items"]) == 5
        assert all(item["read_at"] is None for item in older["items"])
        assert client.get(inbox, headers=outsider).json()["items"] == []
        export = client.get(f"{cases}/{key}/download", headers=alice).json()[
            "case"
        ]
        assert export["revision"] == 9
        assert export["events"][2]["prompt"] == "retry_query"
        assert export["events"][4]["answer"] == "still_affected"
        assert "support-secondary" not in json.dumps(export)
        report = client.get(
            queue + "/summary/download",
            headers=recipient,
        ).json()
        assert report["workflow"] == {
            "requested": 3,
            "answered": 1,
            "pending": 0,
            "closed": 2,
            "mean_reply_minutes": 0.0,
            "handoffs": 1,
        }
        assert key not in json.dumps(
            report,
        ) and "support-secondary" not in json.dumps(report)
        auth.update_user(secondary.user_id, role="user")
        _, new_token = auth.authenticate("support-secondary", "safe-password")
        assert (
            client.get(admin_inbox, headers=_headers(new_token)).status_code
            == 403
        )

    with _client(tmp_path) as restarted:
        items = restarted.get(inbox, headers=alice).json()
        assert items["unread"] == 5 and items["items"][0]["read_at"]
        assert (
            restarted.get(f"{cases}/{key}", headers=alice).json()["followup"][
                "status"
            ]
            == "closed"
        )


def test_support_notice_failure_rolls_back_transition(tmp_path, monkeypatch):
    from qwenpaw.hub import support_cases

    cases = "/api/hub/enterprise/me/support-cases"
    queue = "/api/hub/admin/enterprise/support-cases"
    inbox = "/api/hub/enterprise/me/support-inbox"
    with _client(tmp_path) as client:
        admin = _headers(_register(client, "operator"))
        _, token = _create_user(client, "caller")
        employee = _headers(token)
        key = str(uuid.uuid4())
        client.post(
            cases,
            headers=employee,
            json={"case_id": key, "service": "general", "reason": "access"},
        )
        notify = support_cases.notify

        def failing_notice(*args):
            notify(*args)
            raise RuntimeError("interrupted case write")

        with monkeypatch.context() as patch_notice:
            patch_notice.setattr(support_cases, "notify", failing_notice)
            with pytest.raises(RuntimeError, match="interrupted case write"):
                client.post(
                    f"{queue}/{key}/transition",
                    headers=admin,
                    json={"action": "claim", "revision": 1},
                )
        assert client.get(inbox, headers=employee).json() == {
            "items": [],
            "next_before": None,
            "unread": 0,
        }
        item = client.get(f"{cases}/{key}", headers=employee).json()
        assert (
            item["state"] == "open"
            and item["revision"] == len(item["events"]) == 1
        )


@pytest.mark.parametrize("action", ["release", "withdraw"])
def test_support_followup_closes_on_release_or_withdrawal(tmp_path, action):
    cases = "/api/hub/enterprise/me/support-cases"
    queue = "/api/hub/admin/enterprise/support-cases"
    with _client(tmp_path) as client:
        admin = _headers(_register(client, "operator"))
        _, token = _create_user(client, "caller")
        employee = _headers(token)
        key = str(uuid.uuid4())
        client.post(
            cases,
            headers=employee,
            json={"case_id": key, "service": "general", "reason": "access"},
        )
        admin_case = f"{queue}/{key}/transition"
        assert (
            client.post(
                admin_case,
                headers=admin,
                json={"action": "claim", "revision": 1},
            ).status_code
            == 200
        )
        assert (
            client.post(
                admin_case,
                headers=admin,
                json={
                    "action": "request_followup",
                    "revision": 2,
                    "prompt": "check_access",
                },
            ).status_code
            == 200
        )
        base, actor = (
            (queue, admin) if action == "release" else (cases, employee)
        )
        assert (
            client.post(
                f"{base}/{key}/transition",
                headers=actor,
                json={"action": action, "revision": 3},
            ).status_code
            == 200
        )
        detail = client.get(f"{cases}/{key}", headers=employee).json()
        assert (
            detail["followup"]["status"] == "closed"
            and not detail["needs_reply"]
        )
        assert (
            client.get(queue + "/summary", headers=admin).json()["workflow"][
                "mean_reply_minutes"
            ]
            is None
        )


def test_support_upgrade_preserves_legacy_cases(tmp_path):
    cases = "/api/hub/enterprise/me/support-cases"
    queue = "/api/hub/admin/enterprise/support-cases"
    inbox = "/api/hub/enterprise/me/support-inbox"
    with _client(tmp_path) as client:
        admin = _headers(_register(client, "operator"))
        _, token = _create_user(client, "caller")
        employee = _headers(token)
        key = str(uuid.uuid4())
        assert (
            client.post(
                cases,
                headers=employee,
                json={
                    "case_id": key,
                    "service": "oa",
                    "reason": "unavailable",
                },
            ).status_code
            == 201
        )
        assert (
            client.post(
                f"{queue}/{key}/transition",
                headers=admin,
                json={"action": "claim", "revision": 1},
            ).status_code
            == 200
        )

    with closing(sqlite3.connect(tmp_path / "control.db")) as db, db:
        db.execute("DROP TABLE hub_support_notifications")
        db.execute("DROP TABLE hub_support_followups")

    with _client(tmp_path) as client:
        detail = client.get(f"{cases}/{key}", headers=employee).json()
        assert detail["revision"] == 2 and detail["state"] == "assigned"
        assert detail["followup"] is None
        assert [event["action"] for event in detail["events"]] == [
            "create",
            "claim",
        ]
        assert client.get(inbox, headers=employee).json()["items"] == []
        assert (
            client.post(
                f"{queue}/{key}/transition",
                headers=admin,
                json={
                    "action": "request_followup",
                    "revision": 2,
                    "prompt": "retry_query",
                },
            ).status_code
            == 200
        )
        assert client.get(inbox, headers=employee).json()["unread"] == 1


def test_support_pending_reply_queue_ages_and_paginates_within_owner(
    tmp_path,
    monkeypatch,
):
    from qwenpaw.hub import support_cases

    cases = "/api/hub/enterprise/me/support-cases"
    queue = "/api/hub/admin/enterprise/support-cases"
    observed = datetime.now(timezone.utc).replace(microsecond=0)
    monkeypatch.setattr(support_cases, "utc_now", lambda: observed.isoformat())
    with _client(tmp_path) as client:
        admin = _headers(_register(client, "queue-operator"))
        _, requester = _create_user(client, "requester")
        _, colleague = _create_user(client, "colleague")
        owner, other = _headers(requester), _headers(colleague)
        entries = [
            (str(uuid.uuid4()), owner, timedelta(hours=24)),
            (str(uuid.uuid4()), owner, timedelta(hours=72)),
            (str(uuid.uuid4()), owner, timedelta(hours=72)),
            (str(uuid.uuid4()), owner, timedelta(hours=23, minutes=30)),
            (str(uuid.uuid4()), other, timedelta(hours=80)),
            (str(uuid.uuid4()), owner, None),
        ]
        for key, headers, wait in entries:
            assert (
                client.post(
                    cases,
                    headers=headers,
                    json={
                        "case_id": key,
                        "service": "jira",
                        "reason": "access",
                    },
                ).status_code
                == 201
            )
            if wait is not None:
                assert (
                    client.post(
                        f"{queue}/{key}/transition",
                        headers=admin,
                        json={"action": "claim", "revision": 1},
                    ).status_code
                    == 200
                )
                assert (
                    client.post(
                        f"{queue}/{key}/transition",
                        headers=admin,
                        json={
                            "action": "request_followup",
                            "revision": 2,
                            "prompt": "check_access",
                        },
                    ).status_code
                    == 200
                )
        with closing(sqlite3.connect(tmp_path / "control.db")) as db, db:
            for index, (key, _, wait) in enumerate(entries):
                db.execute(
                    "UPDATE hub_support_cases SET created_at = ? WHERE case_id = ?",
                    (
                        (
                            observed - timedelta(days=5, minutes=index)
                        ).isoformat(),
                        key,
                    ),
                )
                if wait is not None:
                    db.execute(
                        "UPDATE hub_support_followups SET requested_at = ? WHERE case_id = ?",
                        ((observed - wait).isoformat(), key),
                    )

        exact_day, first_long, second_long, recent, foreign, open_case = [
            entry[0] for entry in entries
        ]
        assert (
            client.get(f"{cases}/{open_case}", headers=owner).json()[
                "reply_requested_at"
            ]
            is None
        )
        selection = {
            "order": "oldest_reply",
            "min_reply_hours": 24,
            "limit": 1,
        }
        oldest, tied = sorted((first_long, second_long))
        cursor = None
        for key in [oldest, tied, exact_day]:
            params = {**selection, "before": cursor} if cursor else selection
            page = client.get(cases, headers=owner, params=params).json()
            assert [row["case_id"] for row in page["items"]] == [key]
            cursor = page["next_before"]
        assert cursor is None
        assert (
            client.get(
                cases,
                headers=owner,
                params={**selection, "before": foreign},
            ).status_code
            == 404
        )
        admin_rows = client.get(
            queue,
            headers=admin,
            params={
                "order": "oldest_reply",
                "min_reply_hours": 72,
                "assignment": "mine",
            },
        ).json()["items"]
        assert [row["case_id"] for row in admin_rows] == [
            foreign,
            oldest,
            tied,
        ]
        assert (
            admin_rows[0]["reply_requested_at"]
            == (observed - timedelta(hours=80)).isoformat()
        )
        assert (
            client.get(queue, headers=owner, params=selection).status_code
            == 403
        )
        for invalid in (
            {"order": "unknown"},
            {"min_reply_hours": 721},
            {"min_reply_hours": 0},
            {**selection, "needs_reply": False},
        ):
            assert (
                client.get(cases, headers=owner, params=invalid).status_code
                == 422
            )
        owner_rows = client.get(cases, headers=owner).json()["items"]
        assert [row["case_id"] for row in owner_rows] == [
            exact_day,
            first_long,
            second_long,
            recent,
            open_case,
        ]

        report = client.get(queue + "/summary/download", headers=admin).json()
        assert report["reply_backlog"] == {
            "at_least_24h": 4,
            "at_least_72h": 3,
        }
        assert client.get(queue + "/summary?days=1", headers=admin).json()[
            "reply_backlog"
        ] == {
            "at_least_24h": 0,
            "at_least_72h": 0,
        }
        answered = client.post(
            f"{cases}/{oldest}/transition",
            headers=owner,
            json={
                "action": "answer_followup",
                "revision": 3,
                "answer": "confirmed",
            },
        ).json()
        assert answered["reply_requested_at"] is None
        assert (
            client.get(
                cases,
                headers=owner,
                params={**selection, "before": oldest},
            ).status_code
            == 404
        )
        assert client.get(queue + "/summary", headers=admin).json()[
            "reply_backlog"
        ] == {
            "at_least_24h": 3,
            "at_least_72h": 2,
        }


def test_support_reminders_are_scoped_atomic_and_throttled(
    tmp_path,
    monkeypatch,
):
    from qwenpaw.hub import support_cases

    employee = "/api/hub/enterprise/me/support-cases"
    admin = "/api/hub/admin/enterprise/support-cases"
    notices = "/api/hub/enterprise/me/support-inbox"
    reminders = admin + "/reminders"
    # Advance a synthetic clock without sleeping. The real report time is after all fixtures.
    started = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(
        days=4,
    )
    now = started
    monkeypatch.setattr(support_cases, "utc_now", lambda: now.isoformat())
    with _client(tmp_path) as client:
        first = _headers(_register(client, "reminder-operator"))
        owner, alice_token = _create_user(client, "reminder-owner")
        _, bob_token = _create_user(client, "reminder-other")
        alice, bob = _headers(alice_token), _headers(bob_token)
        auth = client.app.state.auth_service
        other_operator = auth.create_user(
            username="second-operator",
            password="fixture-password",
            role="admin",
        )
        _, operator_token = auth.authenticate(
            "second-operator",
            "fixture-password",
        )
        second = _headers(operator_token)
        a, b, c = (str(uuid.uuid4()) for _ in range(3))

        def change(base, key, headers, action, revision, **fields):
            return client.post(
                f"{base}/{key}/transition",
                headers=headers,
                json={"action": action, "revision": revision, **fields},
            )

        def send(headers, *items):
            return client.post(
                reminders,
                headers=headers,
                json={
                    "items": [
                        {"case_id": key, "revision": rev} for key, rev in items
                    ],
                },
            )

        def case(key, headers=first):
            return client.get(f"{admin}/{key}", headers=headers).json()

        for key, person, operator in (
            (a, alice, first),
            (b, bob, first),
            (c, bob, second),
        ):
            assert (
                client.post(
                    employee,
                    headers=person,
                    json={
                        "case_id": key,
                        "service": "jira",
                        "reason": "access",
                    },
                ).status_code
                == 201
            )
            assert change(admin, key, operator, "claim", 1).status_code == 200
            assert (
                change(
                    admin,
                    key,
                    operator,
                    "request_followup",
                    2,
                    prompt="check_access",
                ).status_code
                == 200
            )

        assert send(alice, (a, 3)).status_code == 403
        assert send(first).status_code == 422
        assert send(first, (a, 3), (a, 4)).status_code == 422
        assert (
            send(
                first,
                *((str(uuid.uuid4()), 3) for _ in range(11)),
            ).status_code
            == 422
        )
        assert (
            client.get(
                employee,
                headers=alice,
                params={"reminder_ready": True},
            ).status_code
            == 422
        )
        assert (
            client.get(
                admin,
                headers=first,
                params={"reminder_ready": True, "assignment": "unassigned"},
            ).status_code
            == 422
        )
        assert case(a)["reminder"] == {
            "status": "waiting",
            "sent": 0,
            "last_sent_at": None,
            "next_at": (started + timedelta(hours=24)).isoformat(),
        }
        now += timedelta(hours=24) - timedelta(seconds=1)
        assert send(first, (a, 3)).status_code == 409
        now += timedelta(seconds=1)
        mine = client.get(
            admin,
            headers=first,
            params={"reminder_ready": True, "assignment": "mine"},
        ).json()
        assert {row["case_id"] for row in mine["items"]} == {a, b}
        assert send(first, (a, 3), (c, 3)).status_code == 409
        assert case(a)["revision"] == 3

        auth.update_user(owner.user_id, disabled=True)
        assert case(a)["reminder"]["status"] == "unavailable"
        assert send(first, (a, 3), (b, 3)).status_code == 409
        assert case(b)["revision"] == 3
        auth.update_user(owner.user_id, disabled=False)
        _, alice_token = auth.authenticate("reminder-owner", "safe-password")
        alice = _headers(alice_token)

        delivered = send(first, (a, 3), (b, 3))
        assert delivered.status_code == 200 and delivered.json() == {"sent": 2}
        assert "no-store" in delivered.headers["Cache-Control"]
        assert send(first, (a, 3)).status_code == 409
        assert send(first, (a, 4)).status_code == 409
        assert case(a)["reminder"]["last_sent_at"] == now.isoformat()
        assert case(a)["reply_requested_at"] == started.isoformat()
        assert case(a)["revision"] == 4
        personal = client.get(f"{employee}/{a}", headers=alice).json()
        assert "reminder" not in personal
        assert personal["events"][-1]["action"] == "remind_followup"
        alice_items = client.get(notices, headers=alice).json()["items"]
        matching = [
            notice
            for notice in alice_items
            if notice["action"] == "remind_followup"
        ]
        assert (
            len(matching) == 1
            and matching[0]["case_id"] == a
            and matching[0]["revision"] == 4
        )
        mark_read = {"ids": [matching[0]["notification_id"]]}
        assert (
            client.post(
                notices + "/read",
                headers=bob,
                json=mark_read,
            ).status_code
            == 404
        )
        assert (
            client.post(
                notices + "/read",
                headers=alice,
                json=mark_read,
            ).json()["updated"]
            == 1
        )
        assert (
            client.get(
                admin,
                headers=first,
                params={"reminder_ready": True, "before": a},
            ).status_code
            == 404
        )
        assert not any(
            notice["case_id"] == a
            for notice in client.get(notices, headers=bob).json()["items"]
        )

        assert (
            change(
                admin,
                a,
                first,
                "handoff",
                4,
                assignee_id=other_operator.user_id,
            ).status_code
            == 200
        )
        assert send(second, (a, 5)).status_code == 409
        now += timedelta(hours=24)
        assert send(first, (a, 5)).status_code == 409
        assert send(second, (a, 5)).json() == {"sent": 1}
        now += timedelta(hours=24)
        assert send(second, (a, 6)).json() == {"sent": 1}
        now += timedelta(hours=24)
        assert case(a, second)["reminder"]["status"] == "limit"
        assert case(a, second)["reminder"]["next_at"] is None
        assert send(second, (a, 7)).status_code == 409
        report = client.get(admin + "/summary/download", headers=first).json()
        assert report["reminders"] == {"sent": 4, "ready": 2, "at_limit": 1}
        assert a not in json.dumps(report)
        assert client.get(admin + "/summary?days=1", headers=first).json()[
            "reminders"
        ] == {
            "sent": 0,
            "ready": 0,
            "at_limit": 0,
        }
        assert (
            change(
                employee,
                a,
                alice,
                "answer_followup",
                7,
                answer="confirmed",
            ).status_code
            == 200
        )
        assert send(second, (a, 8)).status_code == 409
        assert (
            change(
                admin,
                a,
                second,
                "request_followup",
                8,
                prompt="retry_query",
            ).status_code
            == 200
        )
        assert case(a, second)["reminder"]["sent"] == 0
        assert case(a, second)["reminder"]["status"] == "waiting"

        self_case = str(uuid.uuid4())
        assert (
            client.post(
                employee,
                headers=first,
                json={
                    "case_id": self_case,
                    "service": "general",
                    "reason": "other",
                },
            ).status_code
            == 201
        )
        assert change(admin, self_case, first, "claim", 1).status_code == 200
        assert (
            change(
                admin,
                self_case,
                first,
                "request_followup",
                2,
                prompt="retry_query",
            ).status_code
            == 200
        )
        now += timedelta(hours=24)
        assert case(self_case)["reminder"]["status"] == "unavailable"
        assert send(first, (self_case, 3)).status_code == 409

    with _client(tmp_path) as client:
        assert case(b)["reminder"]["sent"] == 1
        assert case(a, second)["reminder"]["sent"] == 0
        assert (
            sum(
                item["action"] == "remind_followup"
                for item in client.get(notices, headers=alice).json()["items"]
            )
            == 3
        )


def test_support_reminder_batch_rolls_back_and_serializes_retries(
    tmp_path,
    monkeypatch,
):
    from concurrent.futures import ThreadPoolExecutor

    from fastapi import HTTPException

    from qwenpaw.hub import support_cases
    from qwenpaw.hub.support_cases import ReminderBatch, SupportCaseStore

    base = "/api/hub/admin/enterprise/support-cases"
    employee = "/api/hub/enterprise/me/support-cases"
    with _client(tmp_path) as client:
        admin = _headers(_register(client, "batch-reminder"))
        _, token = _create_user(client, "batch-owner")
        person = _headers(token)
        actor = client.get("/api/hub/me", headers=admin).json()["user_id"]
        keys = [str(uuid.uuid4()) for _ in range(2)]
        for key in keys:
            assert (
                client.post(
                    employee,
                    headers=person,
                    json={"case_id": key, "service": "oa", "reason": "other"},
                ).status_code
                == 201
            )
            for action, rev, fields in (
                ("claim", 1, {}),
                ("request_followup", 2, {"prompt": "retry_query"}),
            ):
                assert (
                    client.post(
                        f"{base}/{key}/transition",
                        headers=admin,
                        json={"action": action, "revision": rev, **fields},
                    ).status_code
                    == 200
                )
        future = (datetime.now(timezone.utc) + timedelta(hours=25)).isoformat()
        monkeypatch.setattr(support_cases, "utc_now", lambda: future)
        store = SupportCaseStore(tmp_path / "control.db")
        payload = ReminderBatch.model_validate(
            {"items": [{"case_id": key, "revision": 3} for key in keys]},
        )
        notify = support_cases.notify

        def fail_second(db, recipient, audience, key, revision):
            notify(db, recipient, audience, key, revision)
            if key == keys[1]:
                raise RuntimeError("fixture interruption")

        with monkeypatch.context() as test_patch:
            test_patch.setattr(support_cases, "notify", fail_second)
            with pytest.raises(RuntimeError, match="fixture interruption"):
                store.send_reminders(actor, payload)
        assert [
            store.detail(actor, key, admin=True)["revision"] for key in keys
        ] == [3, 3]
        inbox = client.get(
            "/api/hub/enterprise/me/support-inbox",
            headers=person,
        ).json()["items"]
        assert all(item["action"] != "remind_followup" for item in inbox)

        def attempt():
            try:
                return store.send_reminders(actor, payload)
            except HTTPException as error:
                return error.status_code

        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = [
                task.result()
                for task in (
                    executor.submit(attempt),
                    executor.submit(attempt),
                )
            ]
        assert {"sent": 2} in outcomes and 409 in outcomes
        assert [
            store.detail(actor, key, admin=True)["revision"] for key in keys
        ] == [4, 4]


def test_support_views_are_private_versioned_and_apply_current_filters(
    tmp_path,
):
    personal_views = "/api/hub/enterprise/me/support-views"
    admin_views = "/api/hub/admin/enterprise/support-views"
    cases = "/api/hub/enterprise/me/support-cases"
    key = str(uuid.uuid4())
    with _client(tmp_path) as client:
        operator = _headers(_register(client, "view-operator"))
        _, alice_token = _create_user(client, "view-alice")
        _, bob_token = _create_user(client, "view-bob")
        alice, bob = _headers(alice_token), _headers(bob_token)
        endpoint = f"{personal_views}/{key}"
        inputs = {
            "name": "  À vérifier  ",
            "revision": 0,
            "filters": {
                "state": "open",
                "service": "jira",
                "needs_reply": False,
            },
        }
        assert client.get(personal_views).status_code == 401
        assert client.get(admin_views, headers=alice).status_code == 403
        assert (
            client.put(
                f"{admin_views}/{key}",
                headers=alice,
                json=inputs,
            ).status_code
            == 403
        )
        saved = client.put(endpoint, headers=alice, json=inputs)
        assert (
            saved.status_code == 200
            and "no-store" in saved.headers["Cache-Control"]
        )
        view = saved.json()
        assert view["name"] == "À vérifier" and view["revision"] == 1
        assert view["filters"] == inputs["filters"]
        retry = {**inputs, "name": "A\u0300 vérifier"}
        assert client.put(endpoint, headers=alice, json=retry).json() == view
        assert (
            client.put(
                endpoint,
                headers=alice,
                json={**inputs, "name": "Other"},
            ).status_code
            == 409
        )
        assert client.get(personal_views, headers=bob).json() == {"items": []}
        assert (
            client.put(
                endpoint,
                headers=bob,
                json={**inputs, "revision": 1},
            ).status_code
            == 404
        )
        assert (
            client.delete(endpoint + "?revision=1", headers=bob).status_code
            == 404
        )
        assert (
            client.put(
                f"{personal_views}/{uuid.uuid4()}",
                headers=alice,
                json={**inputs, "name": "à VÉRIFIER"},
            ).status_code
            == 409
        )

        for invalid in (
            {"before": str(uuid.uuid4())},
            {"limit": 3},
            {"assignment": "mine"},
            {"reminder_ready": True},
            {"since": "2026-12-12", "until": "2026-12-11"},
            {"needs_reply": False, "order": "oldest_reply"},
        ):
            assert (
                client.put(
                    endpoint,
                    headers=alice,
                    json={**inputs, "filters": invalid},
                ).status_code
                == 422
            )
        for invalid_name in ("   ", "a\nb", "x" * 49):
            assert (
                client.put(
                    endpoint,
                    headers=alice,
                    json={**inputs, "name": invalid_name},
                ).status_code
                == 422
            )

        admin_scope = {
            "name": "Follow-ups",
            "revision": 0,
            "filters": {
                "reminder_ready": True,
                "order": "oldest_reply",
                "assignment": "mine",
            },
        }
        assert (
            client.put(
                f"{admin_views}/{key}",
                headers=operator,
                json=admin_scope,
            ).status_code
            == 200
        )
        assert client.get(personal_views, headers=operator).json() == {
            "items": [],
        }
        assert (
            client.put(
                f"{admin_views}/{key}",
                headers=operator,
                json={
                    **admin_scope,
                    "revision": 1,
                    "filters": {
                        "reminder_ready": True,
                        "assignment": "unassigned",
                    },
                },
            ).status_code
            == 422
        )
        assert (
            client.get(admin_views, headers=operator).json()["items"][0][
                "filters"
            ]
            == admin_scope["filters"]
        )

        selected = str(uuid.uuid4())
        for case_id, headers, service in (
            (selected, alice, "jira"),
            (str(uuid.uuid4()), bob, "jira"),
            (str(uuid.uuid4()), alice, "oa"),
        ):
            assert (
                client.post(
                    cases,
                    headers=headers,
                    json={
                        "case_id": case_id,
                        "service": service,
                        "reason": "access",
                    },
                ).status_code
                == 201
            )
        page = client.get(cases, headers=alice, params=view["filters"]).json()
        assert [row["case_id"] for row in page["items"]] == [selected]
        assert (
            client.post(
                f"{cases}/{selected}/transition",
                headers=alice,
                json={"action": "withdraw", "revision": 1},
            ).status_code
            == 200
        )
        assert (
            client.get(cases, headers=alice, params=view["filters"]).json()[
                "items"
            ]
            == []
        )

        changed = client.put(
            endpoint,
            headers=alice,
            json={
                "name": "Missing access",
                "revision": 1,
                "filters": {"service": "oa"},
            },
        ).json()
        assert (
            changed["revision"] == 2
            and changed["created_at"] == view["created_at"]
        )
        assert (
            client.put(
                endpoint,
                headers=alice,
                json={**inputs, "revision": 1},
            ).status_code
            == 409
        )
        assert (
            client.delete(endpoint + "?revision=1", headers=alice).status_code
            == 409
        )

    with _client(tmp_path) as client:
        assert client.get(personal_views, headers=alice).json()["items"] == [
            changed,
        ]
        assert (
            client.delete(endpoint + "?revision=2", headers=alice).status_code
            == 204
        )
        assert client.get(personal_views, headers=alice).json() == {
            "items": [],
        }
        assert (
            client.get(admin_views, headers=operator).json()["items"][0][
                "view_id"
            ]
            == key
        )


def test_support_view_quota_and_names_serialize_concurrent_creates(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from fastapi import HTTPException
    from qwenpaw.hub.support_views import SupportViewStore

    with _client(tmp_path) as client:
        auth = client.app.state.auth_service
        owner = auth.create_user(
            username="view-quota-owner",
            password="safe-password",
            role="admin",
        )
        store = SupportViewStore(tmp_path / "control.db")
        first = [(str(uuid.uuid4()), f"Queue {index}") for index in range(11)]
        for key, name in first:
            store.save(owner.user_id, "admin", key, name, 0, {})

        def attempt(name):
            try:
                return store.save(
                    owner.user_id,
                    "admin",
                    str(uuid.uuid4()),
                    name,
                    0,
                    {},
                )["revision"]
            except HTTPException as error:
                return error.status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(attempt, ("Last", "Other last"))) == [
                1,
                409,
            ]
        assert len(store.list(owner.user_id, "admin")["items"]) == 12
        assert attempt("Queue 0") == 409
        assert (
            store.save(
                owner.user_id,
                "employee",
                first[0][0],
                first[0][1],
                0,
                {},
            )["revision"]
            == 1
        )
