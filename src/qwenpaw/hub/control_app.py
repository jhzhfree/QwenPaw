# -*- coding: utf-8 -*-
"""FastAPI control plane and server entry point for QwenPaw Hub."""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import aclosing, asynccontextmanager
from pathlib import Path
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Literal
from urllib.parse import quote, unquote
from uuid import uuid4

import httpx
import uvicorn
from fastapi import (
    Depends,
    FastAPI,
    Header,
    HTTPException,
    Path as RoutePath,
    Query,
    Request,
    WebSocket,
)
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import (
    FileResponse,
    JSONResponse,
    Response,
    StreamingResponse,
)
from cryptography.fernet import Fernet
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from ..__version__ import __version__
from ..app.exception_handlers import (
    register_exception_handlers,
    request_validation_error_handler,
)
from ..constant import CORS_ORIGINS
from ..enterprise_chat import (
    EnterpriseAnswer,
    EnterpriseQuestion,
    MANAGED_QUERY_CONTRACT,
    MAX_HISTORY_REQUEST_BYTES,
    MAX_HISTORY_RESPONSE_BYTES,
    PROJECT_CONTRACT_HEADER,
    PROJECT_QUERY_CONTRACT,
    PROJECT_SKILL_CONTRACT,
    QUERY_CONTRACT_HEADER,
    QUERY_CONTRACT_PATH,
    QUERY_ID_HEADER,
    QUERY_ID_PATTERN,
    QUERY_PATH,
    SKILL_CONTRACT_HEADER,
    TOOL_PATH,
    TURN_HEADER,
)
from ..utils.http import is_loopback_host
from ..utils.oauth_callback import HUB_OAUTH_CALLBACK_URL_HEADER
from ..plugins.browser_access import PAWAPP_SCOPE_HEADER
from .access_security import HubAccessSecurity
from .pawapp_access import (
    SESSION_SECONDS,
    clear_sessions,
    issue_session,
    read_session,
    require_session_runtime,
    validate_app_id,
)
from .api_models import (
    AdminUserCreateBody,
    AdminUserPatchBody,
    CredentialBody,
    CredentialsBody,
    LoginBody,
    DockerImagePullBody,
    HubSettingsBody,
    PasswordChangeBody,
    RuntimeCreateBody,
)
from ..user_assets.avatars import AvatarStore
from ..user_assets.avatar_routes import avatar_router
from .ad_auth import ActiveDirectory, DirectoryUnavailable
from .auth import (
    HubAuthService,
    HubAuthSource,
    HubDatabaseBusyError,
    HubSession,
    HubUser,
)
from .platform_access import HubPlatformConnections, mount_platform_routes
from .bootstrap import get_hub_root
from .config import HubConfig, HubConfigStore
from .credentials import TenantCredentialVault
from .delivery_gitlab import delivery_gitlab_router
from .delivery_groups import DeliveryGroups
from .delivery_routes import delivery_router
from .delivery_store import DeliveryStore
from .delivery_subtasks import DeliverySubtasks
from .delivery_execution import DELIVERY_EXECUTION_CIPHER, DeliveryExecutions
from .enterprise import EnterpriseAccess, enterprise_router
from .enterprise_chat import (
    enterprise_chat_router,
    issue_enterprise_turn,
    require_enterprise_model,
)
from .enterprise_operations import (
    check_enterprise,
    employee_enterprise_router,
)
from .enterprise_projects import (
    PROJECT_NOTE_CIPHER,
    ProjectStore,
    cutover_project_scope,
)
from .gateway_archive import ARCHIVE_CIPHER, LegacyArchives
from .project_history import (
    PROJECT_HISTORY_CIPHER,
    ProjectHistoryStore,
    watch_history_retention,
)
from .project_history_routes import history_router
from .project_skill_routes import project_skill_router
from .project_skills import ProjectSkillStore
from .project_routes import project_router
from .query_telemetry import audit_enterprise_query
from .support_routes import support_case_router
from .provisioner import (
    RuntimeModelNetwork,
    RuntimeProvisionerUnavailableError,
)
from .local_provisioner import LocalProcessRuntimeProvisioner
from .docker_images import DockerImagePullStore
from .docker_provisioner import (
    OFFICIAL_DOCKER_IMAGES,
    OFFICIAL_DOCKER_TAGS,
    DockerRuntimeProvisioner,
)
from .models import (
    RuntimeRecord,
    RuntimeSpec,
    RuntimeStartPolicy,
    RuntimeState,
)
from .operations import HubOperationsStore
from .oauth_routes import oauth_callback_route, runtime_oauth_callback_path
from .proxy_limits import (
    ProxyRequestIdleTimeoutError,
    ProxyRequestTooLargeError,
    limited_request_stream,
    send_with_response_header_timeout,
    stream_until_session_end,
)
from .registry import RuntimeRegistry
from .service import RuntimeOperationConflictError, RuntimeService
from .static_files import (
    CompressedStaticFiles,
    resolve_console_response,
    resolve_console_static_dir,
)
from .invitations import InvitationError, InvitationService
from .model_service.storage import GovernanceStore
from .oidc_auth import START_PATH, OidcLogin
from .oidc_routes import oidc_router
from .model_service.catalog import ModelCatalog
from .model_service.budget import TokenBudgetService
from .model_service.gateway import ModelGateway
from .model_service.routes import governance_router
from .model_service.listener import ModelListener
from .model_service.runtime_policy import require_model_route
from . import websocket_proxy


async def _archive_question(
    request: Request, max_bytes: int, idle_seconds: float,
) -> EnterpriseQuestion:
    content = bytearray()
    try:
        async with asyncio.timeout(10):
            async for chunk in limited_request_stream(
                request.stream(),
                max_bytes=min(max_bytes, MAX_HISTORY_REQUEST_BYTES),
                idle_timeout_seconds=idle_seconds,
                completion_event=asyncio.Event(),
            ):
                content.extend(chunk)
        return EnterpriseQuestion.model_validate_json(content)
    except ProxyRequestTooLargeError as error:
        raise HTTPException(413, "Project question is too large") from error
    except (TimeoutError, ProxyRequestIdleTimeoutError) as error:
        raise HTTPException(408, "Project question upload timed out") from error
    except ValidationError as error:
        raise HTTPException(422, "Invalid project question") from error


async def _bounded_project_answer(upstream: httpx.Response) -> EnterpriseAnswer:
    content = bytearray()
    if (
        upstream.status_code != 200
        or upstream.headers.get("content-encoding", "identity") != "identity"
        or upstream.headers.get("content-type", "").split(";", 1)[0] != "application/json"
    ):
        raise HTTPException(502, "Invalid project query response")
    try:
        async with asyncio.timeout(8):
            async for chunk in upstream.aiter_bytes():
                if len(content) + len(chunk) > MAX_HISTORY_RESPONSE_BYTES:
                    raise HTTPException(502, "Project query response is too large")
                content.extend(chunk)
        return EnterpriseAnswer.model_validate_json(content)
    except ValidationError as error:
        raise HTTPException(502, "Invalid project query response") from error
    except TimeoutError as error:
        raise HTTPException(504, "Project answer timed out") from error


def _reserved_project_route(path: str) -> bool:
    return any(
        path == prefix or path.startswith(f"{prefix}/")
        for prefix in (
            "hub/enterprise/projects", "hub/admin/enterprise/projects",
            "hub/admin/enterprise/project-skills",
        )
    )


# HTTP semantics for each structured invitation rejection reason. The
# user-facing message lives next to the reason in invitations.py.
_INVITATION_ERROR_STATUSES = {
    "registration_closed": 403,
    "not_found": 404,
    "already_used": 409,
    "revoked": 410,
    "expired": 410,
}


def build_runtime_service(
    root_dir: Path | None = None,
    hub_config: HubConfig | None = None,
) -> RuntimeService:
    """Build the local service through deployment-neutral interfaces."""
    resolved_root = (root_dir or get_hub_root()).resolve()
    registry = RuntimeRegistry(resolved_root / "control.db")
    credential_vault = TenantCredentialVault(
        registry.database_path,
        resolved_root / "secrets" / ".vault_key",
    )
    local_provisioner = LocalProcessRuntimeProvisioner()
    docker_provisioner = DockerRuntimeProvisioner(resolved_root)

    def runtime_environment(record: Any) -> dict[str, str]:
        environment = credential_vault.resolve_environment(
            tenant_id=record.tenant_id,
            runtime_id=record.runtime_id,
        )
        environment[
            "QWENPAW_RUNTIME_INTERNAL_TOKEN"
        ] = credential_vault.get_or_create_runtime_secret(
            tenant_id=record.tenant_id,
            runtime_id=record.runtime_id,
            name="QWENPAW_RUNTIME_INTERNAL_TOKEN",
        )
        return environment

    return RuntimeService(
        root_dir=resolved_root,
        registry=registry,
        provisioners={
            local_provisioner.name: local_provisioner,
            docker_provisioner.name: docker_provisioner,
        },
        credential_provider=runtime_environment,
        hub_config=hub_config,
    )


def create_hub_app(  # pylint: disable=too-many-statements
    service: RuntimeService | None = None,
    auth_service: HubAuthService | None = None,
    proxy_transport: httpx.AsyncBaseTransport | None = None,
    hub_config: HubConfig | None = None,
    root_dir: Path | None = None,
    public_bind: bool = False,
    model_transport: httpx.AsyncBaseTransport | None = None,
    enterprise_transport: httpx.AsyncBaseTransport | None = None,
    oidc_transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    """Create a Hub control-plane app with an injectable runtime service."""
    runtime_service = service or build_runtime_service(
        root_dir=root_dir,
        hub_config=hub_config,
    )
    config_store = HubConfigStore(runtime_service.registry.database_path)
    effective_config = config_store.ensure(
        hub_config or runtime_service.hub_config,
        available_provisioners=set(runtime_service.provisioners),
    )
    runtime_service.apply_config(effective_config)
    credential_vault = TenantCredentialVault(
        runtime_service.registry.database_path,
        runtime_service.root_dir / "secrets" / ".vault_key",
    )
    hub_auth = auth_service or HubAuthService(
        runtime_service.registry.database_path,
        credential_vault,
    )
    enterprise = EnterpriseAccess.from_environment(enterprise_transport)
    oidc = OidcLogin.from_environment(
        effective_config.control_plane.public_base_url, oidc_transport,
    )
    platform_connections = HubPlatformConnections(
        runtime_service.root_dir,
        hub_auth,
        runtime_service,
        credential_vault,
    )
    governance = GovernanceStore(runtime_service.registry.database_path)
    model_catalog = ModelCatalog(governance, credential_vault)
    model_budgets = TokenBudgetService(governance)
    model_gateway = ModelGateway(model_catalog, model_budgets, model_transport)
    invitations = InvitationService(governance, hub_auth)
    model_listener = ModelListener(governance, model_catalog, model_gateway)
    model_networks: dict[str, RuntimeModelNetwork] = {}
    original_credentials = runtime_service.credential_provider

    def managed_credentials(record):
        values = dict(original_credentials(record))
        network = model_networks[record.provisioner]
        values["QWENPAW_HUB_MODEL_URL"] = network.url(model_listener.port)
        values["QWENPAW_HUB_MODEL_TOKEN"] = model_catalog.issue_token(record)
        return values

    def user_profile(record):
        owner = hub_auth.get_user(record.owner_user_id)
        if owner is None:
            raise ValueError("Runtime owner is unavailable")
        return owner.profile

    runtime_service.profile_provider = user_profile
    runtime_service.credential_provider = managed_credentials
    operations = HubOperationsStore(
        runtime_service.registry.database_path,
        runtime_service.root_dir,
    )
    projects = None
    delivery_groups = None
    delivery_executions = None
    gitlab_run_policy = None
    skills = None
    history = None
    history_days = None
    scope = (
        cutover_project_scope(enterprise, operations.database_path)
        if enterprise
        and (
            enterprise.settings.project_workspaces_enabled
            or "gitlab" in enterprise.cutover_pairs
        )
        else None
    )
    archive_endpoints = {
        service: pair[0]
        for service, pair in (
            enterprise.cutover_pairs.items() if enterprise else ()
        )
        if service in ("oa", "gitlab")
    }
    legacy_archives = None
    if enterprise is not None and archive_endpoints:
        archive_key = credential_vault.get_or_create_system_secret(
            ARCHIVE_CIPHER
        )
        legacy_archives = LegacyArchives(
            operations.database_path,
            Fernet(archive_key.encode()),
            enterprise.issuer,
            enterprise.settings.instance,
            archive_endpoints,
            scope,
        )
    if (
        enterprise is not None
        and enterprise.settings.project_workspaces_enabled
    ):
        assert scope is not None
        if enterprise.settings.project_skills_enabled:
            services = set(enterprise.endpoints)
            if enterprise.knowledge is not None:
                services.add("knowledge")
            skills = ProjectSkillStore(operations, scope, services)
        project_key = credential_vault.get_or_create_system_secret(
            PROJECT_NOTE_CIPHER,
        )
        projects = ProjectStore(
            operations,
            scope,
            Fernet(project_key.encode()),
            skills=skills,
        )
        if enterprise.settings.project_delivery_enabled and enterprise.settings.chat_model_id is not None:
            delivery = DeliveryStore(
                projects, hub_auth,
                gitlab_execution=enterprise.settings.project_delivery_gitlab_execution_enabled,
                gitlab_browse_url=enterprise.gitlab_browse_url,
            )
            subtasks = DeliverySubtasks(delivery, model_gateway, enterprise.settings.chat_model_id)
            if enterprise.settings.project_delivery_gitlab_execution_enabled:
                execution_key = credential_vault.get_or_create_system_secret(
                    DELIVERY_EXECUTION_CIPHER
                )
                delivery_executions = DeliveryExecutions(
                    subtasks,
                    enterprise,
                    Fernet(execution_key.encode()),
                    legacy_archives,
                )
                subtasks.executions = delivery_executions
                gitlab_run_policy = delivery_executions.workload_active
            delivery_groups = DeliveryGroups(delivery, subtasks)
        if enterprise.settings.project_history_enabled:
            history_days = enterprise.settings.project_history_retention_days
            history_key = credential_vault.get_or_create_system_secret(
                PROJECT_HISTORY_CIPHER,
            )
            history = ProjectHistoryStore(
                projects, Fernet(history_key.encode()), history_days,
            )
    if (
        legacy_archives is not None
        and enterprise is not None
        and enterprise.legacy_offline
    ):
        legacy_archives.seal()
    if enterprise is not None and enterprise.settings.chat_tools_enabled:
        model_listener.app.include_router(
            enterprise_chat_router(
                enterprise, hub_auth, model_catalog, operations, projects, history,
            ),
        )
    access_security = HubAccessSecurity(
        effective_config.control_plane.security,
    )
    docker_provisioner = runtime_service.provisioners.get("docker")
    docker_pulls = (
        DockerImagePullStore(docker_provisioner)
        if isinstance(docker_provisioner, DockerRuntimeProvisioner)
        else None
    )

    async def runtime_payload(record: Any) -> dict[str, Any]:
        owner = await run_in_threadpool(
            hub_auth.get_user,
            record.owner_user_id,
        )
        return _runtime_payload(
            runtime_service,
            record,
            owner=owner,
        )

    async def runtime_payloads(records: list[Any]) -> list[dict[str, Any]]:
        owners = await run_in_threadpool(
            hub_auth.get_users,
            {record.owner_user_id for record in records},
        )
        return [
            _runtime_payload(
                runtime_service,
                record,
                owner=owners.get(record.owner_user_id),
            )
            for record in records
        ]

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        background = [
            asyncio.create_task(platform_connections.watch()),
            asyncio.create_task(
                watch_history_retention(operations.database_path, history_days),
            ),
        ]
        if delivery_groups is not None and enterprise is not None:
            background.append(asyncio.create_task(
                delivery_groups.watch(enterprise.settings.project_delivery_block_reminder_hours),
            ))
            if delivery_groups.subtasks is not None:
                background.append(asyncio.create_task(delivery_groups.subtasks.watch()))
                if delivery_groups.subtasks.executions is not None:
                    background.append(asyncio.create_task(delivery_groups.subtasks.executions.watch()))
        try:
            await run_in_threadpool(model_gateway.recover)
            model_networks.clear()
            for name, status in runtime_service.provisioner_statuses().items():
                if status["available"]:
                    try:
                        network = await run_in_threadpool(
                            runtime_service.provisioners[name].model_network,
                        )
                        await run_in_threadpool(
                            model_listener.check_host,
                            network.bind_host,
                        )
                    except (OSError, RuntimeProvisionerUnavailableError):
                        runtime_service.disable_provisioner(
                            name,
                            "The Hub cannot bind this runtime's "
                            "model network on the host.",
                        )
                    else:
                        model_networks[name] = network
            bind_hosts = {item.bind_host for item in model_networks.values()}
            async with model_listener.serve(bind_hosts):
                yield
        finally:
            for task in background:
                task.cancel()
            await asyncio.gather(*background, return_exceptions=True)
            if docker_pulls is not None:
                await run_in_threadpool(docker_pulls.close)
            await run_in_threadpool(runtime_service.close)

    app = FastAPI(title="QwenPaw Hub", lifespan=lifespan)
    register_exception_handlers(app)

    @app.exception_handler(DirectoryUnavailable)
    @app.exception_handler(HubDatabaseBusyError)
    async def session_check_unavailable(
        _request: Request,
        exc: DirectoryUnavailable | HubDatabaseBusyError,
    ) -> JSONResponse:
        detail = (
            "Active Directory is unavailable."
            if isinstance(exc, DirectoryUnavailable)
            else str(exc)
        )
        return JSONResponse(
            status_code=503, content={"detail": detail}, headers={"Retry-After": "2"},
        )

    @app.exception_handler(RequestValidationError)
    async def hub_validation_error(
        request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        # Validation errors can contain the rejected body, including passwords.
        route = request.scope.get("route")
        if getattr(route, "path", None) == "/api/auth/login":
            return JSONResponse(
                status_code=422,
                content={"detail": "Invalid login request."},
            )
        return await request_validation_error_handler(request, exc)

    if CORS_ORIGINS:
        origins = [item.strip() for item in CORS_ORIGINS.split(",")]
        if "*" in origins:
            raise ValueError("Hub credentialed CORS requires explicit origins")
        app.add_middleware(
            CORSMiddleware,
            allow_origins=[origin for origin in origins if origin],
            allow_credentials=True,
            expose_headers=[QUERY_ID_HEADER],
            allow_methods=["*"],
            allow_headers=["*"],
        )
    app.state.runtime_service = runtime_service
    app.state.auth_service = hub_auth
    app.state.hub_config = effective_config
    app.state.config_store = config_store
    app.state.operations = operations
    app.state.access_security = access_security
    app.state.docker_pulls = docker_pulls

    def require_loopback_runtime(record: RuntimeRecord) -> None:
        if not is_loopback_host(record.host):
            raise HTTPException(
                status_code=503,
                detail="Managed runtime endpoint must be loopback-only",
            )

    def runtime_url(
        record: RuntimeRecord,
        *,
        scheme: str,
        path: str,
        query: bytes = b"",
    ) -> httpx.URL:
        require_loopback_runtime(record)
        return httpx.URL(
            scheme=scheme,
            host=record.host.strip().strip("[]"),
            port=record.port,
            path=path,
            query=query,
        )

    def require_session(
        authorization: str | None = Header(default=None),
    ) -> HubSession:
        prefix = "Bearer "
        token = (
            authorization[len(prefix) :]
            if authorization and authorization.startswith(prefix)
            else ""
        )
        session = hub_auth.verify_session(token) if token else None
        if session is None:
            raise HTTPException(status_code=401, detail="Not authenticated")
        return session

    def require_user(session: HubSession = Depends(require_session)) -> HubUser:
        return session.user

    def require_admin(user: HubUser = Depends(require_user)) -> HubUser:
        if not user.is_admin:
            raise HTTPException(
                status_code=403,
                detail="Administrator permission required",
            )
        return user

    if enterprise is not None:
        app.include_router(
            enterprise_router(
                enterprise, hub_auth, require_session, credential_vault, operations,
                gitlab_run_policy=gitlab_run_policy,
                legacy_archives=legacy_archives,
                require_admin=require_admin,
                capture_gitlab=delivery_executions.capture_legacy
                if delivery_executions
                else None,
                publish_gitlab=delivery_executions.review_legacy
                if delivery_executions
                else None,
            )
        )
    app.include_router(employee_enterprise_router(enterprise, operations, require_session))

    avatar_store = AvatarStore(
        runtime_service.root_dir / "profile" / "avatars.sqlite3",
    )

    def avatar_owner(user: HubUser = Depends(require_user)) -> str:
        return user.user_id

    app.include_router(
        avatar_router(lambda: avatar_store, avatar_owner),
        prefix="/api",
    )

    def require_personal_runtime_session(
        path: str,
        request: Request,
        authorization: str | None = Header(default=None),
    ) -> HubSession:
        if authorization is None:
            session = read_session(hub_auth, request, path)
            if session is not None:
                authenticated, payload = session
                request.state.pawapp_session = payload
                return authenticated
        # Match decoding by the Runtime ASGI server and file preview router.
        normalized_path = unquote(unquote(path)).replace("\\", "/")
        # Native file previews cannot attach an Authorization header.
        if (
            authorization is None
            and request.method in {"GET", "HEAD"}
            and path.startswith("files/preview/")
            and not {".", ".."}.intersection(normalized_path.split("/"))
        ):
            token = request.query_params.get("token", "")
            authorization = f"Bearer {token}"
        return require_session(authorization)

    async def wait_for_directory_session_end(session: HubSession) -> int:
        """Watch directory access for an already connected client."""
        current = session
        while current.directory_checked_until is not None:
            await asyncio.sleep(max(0, current.directory_checked_until - time.monotonic()))
            try:
                refreshed = await run_in_threadpool(hub_auth.refresh_session, current)
            except (DirectoryUnavailable, HubDatabaseBusyError):
                return 1013
            if refreshed is None:
                break
            current = refreshed
        return 4401

    app.include_router(
        support_case_router(operations, require_user, require_admin)
    )

    def require_local_accounts() -> None:
        try:
            hub_auth.require_local_accounts()
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

    def require_auth_access(request: Request, action: str) -> str:
        client_ip = access_security.client_ip(request)
        if access_security.is_blacklisted(client_ip):
            raise HTTPException(
                status_code=403,
                detail="This IP address is blocked by the Hub administrator.",
            )
        retry_after = access_security.retry_after(action, client_ip)
        if retry_after is not None:
            raise HTTPException(
                status_code=429,
                detail="Too many authentication attempts. Try again later.",
                headers={"Retry-After": str(retry_after)},
            )
        return client_ip

    async def require_runtime_access(
        runtime_id: str,
        user: HubUser,
    ) -> None:
        try:
            record = await run_in_threadpool(
                runtime_service.get,
                runtime_id,
            )
        except KeyError as exc:
            raise HTTPException(
                status_code=404,
                detail="Runtime not found",
            ) from exc
        if not user.is_admin and record.owner_user_id != user.user_id:
            raise HTTPException(status_code=404, detail="Runtime not found")

    def personal_tenant_id(user: HubUser) -> str:
        return f"personal-{user.user_id}"

    async def record_audit(
        user: HubUser,
        action: str,
        resource_type: str,
        resource_id: str,
        detail: dict[str, Any] | None = None,
        *,
        outcome: str = "success",
        remote_address: str | None = None,
    ) -> None:
        await run_in_threadpool(
            operations.record,
            actor_user_id=user.user_id,
            actor_username=user.username,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            detail=detail,
            outcome=outcome,
            remote_address=remote_address,
        )

    async def record_auth_event(
        action: str,
        username: str,
        remote_address: str,
        *,
        outcome: str,
        user: HubUser | None = None,
        reason: str | None = None,
        requested_auth_source: HubAuthSource | None = None,
    ) -> None:
        """Persist one authentication attempt on a best-effort basis.

        Rejected attempts have no authenticated actor yet, so the
        attempted username is the only usable identity. Telemetry must
        never turn a granted login into a server error, nor replace the
        real rejection status of a failed attempt, so store failures are
        logged instead of propagated.
        """
        detail = {"reason": reason} if reason else {}
        if user is not None:
            detail["auth_source"] = user.auth_source
        elif requested_auth_source is not None:
            detail["requested_auth_source"] = requested_auth_source
        try:
            await run_in_threadpool(
                operations.record,
                actor_user_id=user.user_id if user is not None else "",
                actor_username=(
                    user.username if user is not None else username
                ),
                action=action,
                resource_type="user",
                resource_id=(user.user_id if user is not None else username),
                detail=detail or None,
                outcome=outcome,
                remote_address=remote_address,
            )
        except Exception:  # pylint: disable=broad-except
            logging.getLogger(__name__).warning(
                "Hub authentication audit event %s was not persisted",
                action,
            )

    app.include_router(
        oidc_router(oidc, hub_auth, access_security, record_auth_event),
    )

    async def personal_runtime(user: HubUser) -> RuntimeRecord:
        try:
            runtime_service.require_provisioner_available(
                runtime_service.default_provisioner,
            )
        except RuntimeProvisionerUnavailableError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        records = await run_in_threadpool(
            runtime_service.list,
            user.user_id,
        )
        preferred = next(
            (
                record
                for record in records
                if record.metadata.get("hub_default") is True
            ),
            None,
        )
        record = preferred or (records[0] if records else None)
        if record is None:
            runtime_id = f"personal-{user.user_id[:24]}"
            try:
                record = await run_in_threadpool(
                    runtime_service.create,
                    RuntimeSpec(
                        runtime_id=runtime_id,
                        tenant_id=personal_tenant_id(user),
                        owner_user_id=user.user_id,
                        metadata={"hub_default": True},
                    ),
                )
            except ValueError as exc:
                record = await run_in_threadpool(
                    runtime_service.get,
                    runtime_id,
                )
                if record.owner_user_id != user.user_id:
                    raise HTTPException(
                        status_code=409,
                        detail="Personal runtime ID is unavailable",
                    ) from exc
        return record

    async def ensure_personal_runtime(user: HubUser) -> RuntimeRecord:
        record = await personal_runtime(user)
        if record.desired_state is RuntimeState.STOPPED:
            detail = (
                "Personal runtime was disabled by an administrator."
                if record.start_policy is RuntimeStartPolicy.ADMIN_ONLY
                else "Personal runtime is stopped. Restart it to continue."
            )
            raise HTTPException(status_code=423, detail=detail)
        if record.state is RuntimeState.FAILED:
            raise HTTPException(
                status_code=503,
                detail=record.last_error
                or (
                    "Personal QwenPaw failed to start. "
                    "Resolve the failure and restart it explicitly."
                ),
            )
        if record.state is not RuntimeState.RUNNING:
            try:
                record = await runtime_service.execute(
                    "start",
                    record.runtime_id,
                )
            except RuntimeOperationConflictError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            except Exception as exc:
                raise HTTPException(
                    status_code=503,
                    detail=f"Personal QwenPaw failed to start: {exc}",
                ) from exc
        return record

    async def validate_credential_scope(
        scope: str,
        user: HubUser,
    ) -> None:
        if scope == "tenant":
            return
        prefix = "runtime:"
        if not scope.startswith(prefix):
            raise HTTPException(
                status_code=400,
                detail="Invalid credential scope",
            )
        runtime_id = scope[len(prefix) :]
        try:
            record = await run_in_threadpool(
                runtime_service.get,
                runtime_id,
            )
        except KeyError as exc:
            raise HTTPException(
                status_code=404,
                detail="Runtime not found",
            ) from exc
        if record.owner_user_id != user.user_id:
            raise HTTPException(status_code=404, detail="Runtime not found")

    app.include_router(
        governance_router(
            governance,
            model_catalog,
            model_budgets,
            model_gateway,
            invitations,
            hub_auth,
            require_user,
            require_admin,
            require_local_accounts,
            record_audit,
        ),
    )
    app.state.model_listener = model_listener
    app.state.model_catalog = model_catalog
    app.state.model_budgets = model_budgets
    app.state.model_gateway = model_gateway

    @app.get("/api/hub/healthz")
    async def healthz(
        user: HubUser = Depends(require_user),
    ) -> dict[str, Any]:
        runtime_available = runtime_service.runtime_available()
        record = await personal_runtime(user) if runtime_available else None
        if (
            record is not None
            and record.desired_state is not RuntimeState.STOPPED
            and record.state in {RuntimeState.CREATED, RuntimeState.STOPPED}
        ):
            try:
                runtime_service.submit("start", record.runtime_id)
            except RuntimeOperationConflictError:
                pass
        active_operation = (
            runtime_service.active_operation(record.runtime_id)
            if record is not None
            else None
        )
        if record is not None and active_operation is None:
            record = await run_in_threadpool(
                runtime_service.get,
                record.runtime_id,
            )
        runtime_state = (
            RuntimeState.STARTING
            if active_operation in {"start", "restart", "rebuild"}
            else record.state
            if record is not None
            else None
        )
        security_levels = {
            name: provisioner.security_level
            for name, provisioner in runtime_service.provisioners.items()
        }
        return {
            "status": (
                "ok"
                if runtime_available
                and runtime_state is not RuntimeState.FAILED
                else "degraded"
            ),
            "mode": "hub",
            "security_levels": security_levels,
            "provisioners": sorted(runtime_service.provisioners),
            "provisioner_statuses": runtime_service.provisioner_statuses(),
            "default_provisioner": runtime_service.default_provisioner,
            "runtime_available": runtime_available,
            **({"enterprise_integrations": True} if enterprise is not None else {}),
            "runtime_state": runtime_state.value if runtime_state else None,
            "runtime_desired_state": (
                record.desired_state.value if record else None
            ),
            "runtime_start_policy": (
                record.start_policy.value if record else None
            ),
            "runtime_last_error": record.last_error if record else None,
        }

    @app.get("/api/version")
    async def version() -> dict[str, str]:
        """Return a public-safe control-plane readiness payload."""
        return {"version": __version__}

    @app.get("/api/auth/status")
    async def auth_status() -> dict[str, object]:
        result = await run_in_threadpool(hub_auth.status)
        if oidc is not None:
            result["oidc"] = {
                "password_login_enabled": oidc.settings.password_login_enabled,
                "start_url": f"{oidc.base_url}{START_PATH}",
            }
        return result

    @app.post("/api/auth/register")
    async def register(
        body: CredentialsBody,
        request: Request,
    ) -> dict[str, object]:
        require_local_accounts()
        client_ip = require_auth_access(request, "registration")
        access_security.record_attempt("registration", client_ip)
        try:
            mode = await run_in_threadpool(hub_auth.registration_mode)
            if mode == "invite" and await run_in_threadpool(
                hub_auth.user_count,
            ):
                user, token = await run_in_threadpool(
                    invitations.redeem,
                    body.invite_code or "",
                    body.username,
                    body.password,
                )
            else:
                user, token = await run_in_threadpool(
                    hub_auth.register,
                    body.username,
                    body.password,
                )
        except InvitationError as exc:
            await record_auth_event(
                "auth.register",
                body.username,
                client_ip,
                outcome="failure",
                reason=f"invitation.{exc.reason}",
            )
            raise HTTPException(
                status_code=_INVITATION_ERROR_STATUSES.get(exc.reason, 403),
                detail=str(exc),
            ) from exc
        except PermissionError as exc:
            await record_auth_event(
                "auth.register",
                body.username,
                client_ip,
                outcome="failure",
                reason=str(exc),
            )
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except HubDatabaseBusyError as exc:
            raise HTTPException(
                status_code=503,
                detail=str(exc),
                headers={"Retry-After": "1"},
            ) from exc
        except ValueError as exc:
            await record_auth_event(
                "auth.register",
                body.username,
                client_ip,
                outcome="failure",
                reason=str(exc),
            )
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        await record_audit(
            user,
            "auth.register",
            "user",
            user.user_id,
            {"role": user.role},
            remote_address=client_ip,
        )
        return {
            "token": token,
            "username": user.username,
            "user": user.to_dict(),
        }

    @app.post("/api/auth/login")
    async def login(
        body: LoginBody,
        request: Request,
    ) -> dict[str, object]:
        client_ip = require_auth_access(request, "login")
        if oidc is not None and not oidc.settings.password_login_enabled:
            raise HTTPException(403, "Use enterprise single sign-on.")
        try:
            user, token = await run_in_threadpool(
                hub_auth.authenticate,
                body.username,
                body.password,
                auth_source=body.auth_source,
            )
        except DirectoryUnavailable as exc:
            await record_auth_event(
                "auth.login",
                body.username,
                client_ip,
                outcome="failure",
                requested_auth_source=body.auth_source,
                reason="directory_unavailable",
            )
            raise HTTPException(
                status_code=503,
                detail="Active Directory is unavailable.",
            ) from exc
        except HubDatabaseBusyError as exc:
            raise HTTPException(
                status_code=503,
                detail=str(exc),
                headers={"Retry-After": "1"},
            ) from exc
        except PermissionError as exc:
            access_security.record_attempt("login", client_ip)
            await record_auth_event(
                "auth.login",
                body.username,
                client_ip,
                outcome="failure",
                requested_auth_source=body.auth_source,
                reason=str(exc),
            )
            raise HTTPException(
                status_code=401,
                detail="Invalid username or password.",
            ) from exc
        access_security.clear("login", client_ip)
        await record_auth_event(
            "auth.login",
            body.username,
            client_ip,
            outcome="success",
            user=user,
        )
        return {
            "token": token,
            "username": user.username,
            "user": user.to_dict(),
        }

    @app.get("/api/auth/verify")
    async def verify(
        user: HubUser = Depends(require_user),
    ) -> dict[str, object]:
        return {
            "valid": True,
            "username": user.username,
            "user": user.to_dict(),
        }

    @app.get("/api/hub/me")
    async def current_identity(
        user: HubUser = Depends(require_user),
    ) -> dict[str, object]:
        return user.to_dict()

    @app.post("/api/auth/sessions/revoke", status_code=204)
    async def revoke_sessions(
        request: Request,
        user: HubUser = Depends(require_user),
    ) -> Response:
        await run_in_threadpool(hub_auth.revoke_user_sessions, user)
        await record_auth_event(
            "auth.revoke_sessions", "", access_security.client_ip(request),
            outcome="success", user=user,
        )
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    @app.post("/api/hub/me/password")
    async def change_password(
        body: PasswordChangeBody,
        user: HubUser = Depends(require_user),
    ) -> dict[str, object]:
        require_local_accounts()
        if user.auth_source == "ad":
            raise HTTPException(409, "Change your password in Active Directory.")
        updated = await run_in_threadpool(
            hub_auth.change_password,
            user.user_id,
            body.new_password,
        )
        await record_audit(
            updated,
            "auth.password_change",
            "user",
            updated.user_id,
        )
        return updated.to_dict()

    @app.post("/api/hub/me/runtime/restart")
    async def restart_own_runtime(
        user: HubUser = Depends(require_user),
    ) -> dict[str, Any]:
        record = await personal_runtime(user)
        try:
            restarted = await runtime_service.execute(
                "restart",
                record.runtime_id,
                owner_initiated=True,
            )
        except RuntimeOperationConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=423, detail=str(exc)) from exc
        except RuntimeProvisionerUnavailableError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=503,
                detail=f"Personal QwenPaw failed to restart: {exc}",
            ) from exc
        await record_audit(
            user,
            "runtime.restart",
            "runtime",
            restarted.runtime_id,
        )
        return await runtime_payload(restarted)

    @app.get("/api/hub/admin/users")
    async def list_users(
        _: HubUser = Depends(require_admin),
        page: int = Query(default=1, ge=1),
        page_size: int = Query(default=20, ge=1, le=100),
        query: str | None = Query(default=None, alias="q", max_length=128),
        role: str | None = Query(default=None),
        disabled: bool | None = Query(default=None),
    ) -> dict[str, object]:
        try:
            users, total = await run_in_threadpool(
                hub_auth.list_users_page,
                page=page,
                page_size=page_size,
                query=query,
                role=role,
                disabled=disabled,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _page_payload(
            [listed_user.to_dict() for listed_user in users],
            page,
            page_size,
            total,
        )

    @app.post("/api/hub/admin/users", status_code=201)
    async def create_user(
        body: AdminUserCreateBody,
        admin: HubUser = Depends(require_admin),
    ) -> dict[str, object]:
        require_local_accounts()
        try:
            user = await run_in_threadpool(
                hub_auth.create_user,
                username=body.username,
                password=body.password,
                role=body.role,
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        await record_audit(
            admin,
            "user.create",
            "user",
            user.user_id,
            {
                "role": user.role,
                "username": user.username,
                "auth_source": user.auth_source,
            },
        )
        return user.to_dict()

    @app.patch("/api/hub/admin/users/{user_id}")
    async def patch_user(
        user_id: str,
        body: AdminUserPatchBody,
        admin: HubUser = Depends(require_admin),
    ) -> dict[str, object]:
        require_local_accounts()
        try:
            user = await run_in_threadpool(
                hub_auth.update_user,
                user_id,
                role=body.role,
                disabled=body.disabled,
                actor_user_id=admin.user_id,
                profile=(
                    body.profile.model_dump(exclude_unset=True)
                    if body.profile is not None
                    else None
                ),
            )
        except KeyError as exc:
            raise HTTPException(
                status_code=404,
                detail="User not found",
            ) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        await record_audit(
            admin,
            "user.update",
            "user",
            user_id,
            {"disabled": user.disabled, "role": user.role},
        )
        return user.to_dict()

    @app.get("/api/hub/admin/settings")
    async def get_hub_settings(
        _: HubUser = Depends(require_admin),
    ) -> dict[str, object]:
        config, revision, updated_at = await run_in_threadpool(
            config_store.snapshot,
        )
        config_payload = config.model_dump(mode="json")
        return {
            "config": config_payload,
            "revision": revision,
            "updated_at": updated_at,
            "available_provisioners": sorted(runtime_service.provisioners),
        }

    @app.put("/api/hub/admin/settings")
    async def update_hub_settings(
        body: HubSettingsBody,
        admin: HubUser = Depends(require_admin),
    ) -> dict[str, object]:
        if public_bind and body.config.control_plane.public_base_url is None:
            raise HTTPException(
                status_code=422,
                detail="Public Hub binding requires public_base_url",
            )
        if oidc is not None and body.config.control_plane.public_base_url != oidc.base_url:
            raise HTTPException(409, "Change the OIDC public URL in the startup configuration.")
        if hub_auth.directory_managed:
            current, _, _ = await run_in_threadpool(config_store.snapshot)
            requested = body.config.control_plane
            stored = current.control_plane
            if (
                requested.registration.mode is not None
                and requested.registration.mode != stored.registration.mode
            ) or (
                requested.security.registration_rate_limit
                != stored.security.registration_rate_limit
            ):
                require_local_accounts()
        try:
            config, revision, updated_at = await run_in_threadpool(
                config_store.update,
                body.config,
                expected_revision=body.revision,
                available_provisioners=set(runtime_service.provisioners),
                updated_by_user_id=admin.user_id,
            )
            await run_in_threadpool(runtime_service.apply_config, config)
            access_security.configure(config.control_plane.security)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        app.state.hub_config = config
        await record_audit(
            admin,
            "settings.update",
            "setting",
            "hub_config",
            {"revision": revision},
        )
        return {
            "config": config.model_dump(mode="json"),
            "revision": revision,
            "updated_at": updated_at,
            "available_provisioners": sorted(runtime_service.provisioners),
        }

    @app.get("/api/hub/credentials")
    async def list_credentials(
        user: HubUser = Depends(require_user),
        page: int = Query(default=1, ge=1),
        page_size: int = Query(default=20, ge=1, le=100),
        query: str | None = Query(default=None, alias="q", max_length=128),
        scope: str | None = Query(default=None, max_length=128),
    ) -> dict[str, object]:
        items, total = await run_in_threadpool(
            credential_vault.list_metadata_page,
            tenant_id=personal_tenant_id(user),
            page=page,
            page_size=page_size,
            query=query,
            scope=scope,
        )
        return _page_payload(
            items,
            page,
            page_size,
            total,
        )

    @app.put("/api/hub/credentials", status_code=204)
    async def put_credential(
        body: CredentialBody,
        user: HubUser = Depends(require_user),
    ) -> None:
        await validate_credential_scope(body.scope, user)
        try:
            await run_in_threadpool(
                credential_vault.put,
                tenant_id=personal_tenant_id(user),
                scope=body.scope,
                name=body.name,
                value=body.value,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await record_audit(
            user,
            "credential.store",
            "credential",
            f"{body.scope}:{body.name}",
        )

    @app.delete("/api/hub/credentials/{scope}/{name}", status_code=204)
    async def delete_credential(
        scope: str,
        name: str,
        user: HubUser = Depends(require_user),
    ) -> None:
        await validate_credential_scope(scope, user)
        try:
            await run_in_threadpool(
                credential_vault.delete,
                tenant_id=personal_tenant_id(user),
                scope=scope,
                name=name,
            )
        except KeyError as exc:
            raise HTTPException(
                status_code=404,
                detail="Credential not found",
            ) from exc
        await record_audit(
            user,
            "credential.delete",
            "credential",
            f"{scope}:{name}",
        )

    @app.get("/api/hub/images")
    async def list_runtime_images(
        _: HubUser = Depends(require_admin),
    ) -> dict[str, object]:
        """List administrator-managed Docker image choices and status."""
        provisioner = runtime_service.provisioners.get("docker")
        status = runtime_service.provisioner_statuses().get("docker")
        policy = runtime_service.hub_config.runtime.docker
        official = []
        if isinstance(provisioner, DockerRuntimeProvisioner):
            available = bool(status and status.get("available"))
            for source, repository in OFFICIAL_DOCKER_IMAGES.items():
                for tag in OFFICIAL_DOCKER_TAGS:
                    reference = f"{repository}:{tag}"
                    official.append(
                        {
                            "source": source,
                            "reference": reference,
                            "tag": tag,
                            "downloaded": (
                                await run_in_threadpool(
                                    provisioner.image_exists,
                                    reference,
                                )
                                if available
                                else False
                            ),
                        },
                    )
        local_images: list[dict[str, object]] = []
        if (
            isinstance(provisioner, DockerRuntimeProvisioner)
            and status
            and status.get("available")
        ):
            local_images = await run_in_threadpool(provisioner.list_images)
        return {
            "available": bool(status and status.get("available")),
            "reason": status.get("reason") if status else None,
            "sources": OFFICIAL_DOCKER_IMAGES,
            "official_images": official,
            "local_images": local_images,
            "policy": policy.model_dump(),
        }

    @app.get("/api/hub/images/pulls")
    async def list_image_pulls(
        _: HubUser = Depends(require_admin),
    ) -> list[dict[str, object]]:
        """List current and recent Docker image pulls."""
        if docker_pulls is None:
            return []
        pulls = await run_in_threadpool(docker_pulls.list)
        return [pull.to_dict() for pull in pulls]

    @app.get("/api/hub/images/pulls/{pull_id}")
    async def get_image_pull(
        pull_id: str,
        _: HubUser = Depends(require_admin),
    ) -> dict[str, object]:
        """Return one Docker image pull status."""
        if docker_pulls is None:
            raise HTTPException(
                status_code=503,
                detail="Docker is unavailable",
            )
        try:
            pull = await run_in_threadpool(docker_pulls.get, pull_id)
        except KeyError as exc:
            raise HTTPException(
                status_code=404,
                detail="Pull not found",
            ) from exc
        return pull.to_dict()

    @app.post("/api/hub/images/pulls", status_code=202)
    async def pull_runtime_image(
        body: DockerImagePullBody,
        user: HubUser = Depends(require_admin),
    ) -> dict[str, object]:
        """Start a deduplicated Docker image pull."""
        if docker_pulls is None:
            raise HTTPException(
                status_code=503,
                detail="Docker is unavailable",
            )
        try:
            runtime_service.require_provisioner_available("docker")
            pull = await run_in_threadpool(
                docker_pulls.submit,
                body.reference,
            )
        except RuntimeProvisionerUnavailableError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await record_audit(
            user,
            "image.pull",
            "docker_image",
            body.reference,
            {"pull_id": pull.pull_id},
        )
        return pull.to_dict()

    @app.get("/api/hub/runtimes")
    async def list_runtimes(
        user: HubUser = Depends(require_user),
        page: int = Query(default=1, ge=1),
        page_size: int = Query(default=20, ge=1, le=100),
        query: str | None = Query(default=None, alias="q", max_length=128),
        state: RuntimeState | None = Query(default=None),
        provisioner: str | None = Query(default=None, max_length=64),
        owner: str | None = Query(default=None, max_length=128),
        owner_id: str | None = Query(default=None, max_length=64),
    ) -> dict[str, object]:
        owner_user_id = owner_id if user.is_admin else user.user_id
        records, total = await run_in_threadpool(
            runtime_service.list_page,
            page=page,
            page_size=page_size,
            owner_user_id=owner_user_id,
            query=query,
            state=state,
            provisioner=provisioner,
            owner=owner if user.is_admin else None,
        )
        items = await runtime_payloads(records)
        return _page_payload(items, page, page_size, total)

    @app.post("/api/hub/runtimes", status_code=201)
    async def create_runtime(
        body: RuntimeCreateBody,
        user: HubUser = Depends(require_user),
    ) -> dict[str, Any]:
        async def audit_creation_failure(reason: str) -> None:
            """Audit one denied creation without masking its real status."""
            try:
                await record_audit(
                    user,
                    "runtime.create",
                    "runtime",
                    body.runtime_id,
                    {
                        "auto_start": body.auto_start,
                        "reason": reason[:200],
                    },
                    outcome="failure",
                )
            except Exception:  # pylint: disable=broad-except
                logging.getLogger(__name__).warning(
                    "Hub runtime.create failure audit was not persisted",
                )

        reserved_metadata = {"local", "docker", "user_profile"} & set(
            body.metadata,
        )
        if reserved_metadata:
            await audit_creation_failure(
                "Runtime backend settings are administrator-controlled."
                f" rejected keys: {sorted(reserved_metadata)}",
            )
            raise HTTPException(
                status_code=400,
                detail=(
                    "Runtime backend settings are " "administrator-controlled."
                ),
            )

        try:
            record = await run_in_threadpool(
                runtime_service.create,
                RuntimeSpec(
                    runtime_id=body.runtime_id,
                    tenant_id=personal_tenant_id(user),
                    owner_user_id=user.user_id,
                    provisioner=None,
                    metadata=body.metadata,
                ),
            )
            if body.auto_start:
                record = await runtime_service.execute(
                    "start",
                    body.runtime_id,
                )
        except RuntimeOperationConflictError as exc:
            await audit_creation_failure(str(exc))
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except RuntimeProvisionerUnavailableError as exc:
            await audit_creation_failure(str(exc))
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except ValueError as exc:
            await audit_creation_failure(str(exc))
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except Exception as exc:
            await audit_creation_failure(str(exc))
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        await record_audit(
            user,
            "runtime.create",
            "runtime",
            record.runtime_id,
            {
                "auto_start": body.auto_start,
                "provisioner": record.provisioner,
            },
        )
        return await runtime_payload(record)

    @app.get("/api/hub/runtimes/{runtime_id}")
    async def get_runtime(
        runtime_id: str,
        user: HubUser = Depends(require_user),
    ) -> dict[str, Any]:
        await require_runtime_access(runtime_id, user)
        try:
            record = await run_in_threadpool(
                runtime_service.status,
                runtime_id,
            )
        except KeyError as exc:
            raise HTTPException(
                status_code=404,
                detail="Runtime not found",
            ) from exc
        return await runtime_payload(record)

    @app.post("/api/hub/runtimes/{runtime_id}/start")
    async def start_runtime(
        runtime_id: str,
        user: HubUser = Depends(require_admin),
    ) -> dict[str, Any]:
        await require_runtime_access(runtime_id, user)
        try:
            record = await runtime_service.execute(
                "start",
                runtime_id,
            )
        except RuntimeOperationConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except RuntimeProvisionerUnavailableError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(
                status_code=404,
                detail="Runtime not found",
            ) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        await record_audit(
            user,
            "runtime.start",
            "runtime",
            runtime_id,
        )
        return await runtime_payload(record)

    @app.post("/api/hub/runtimes/{runtime_id}/rebuild")
    async def rebuild_runtime(
        runtime_id: str,
        user: HubUser = Depends(require_admin),
    ) -> dict[str, Any]:
        """Rebuild a Docker runtime with the current global image."""
        await require_runtime_access(runtime_id, user)
        try:
            record = await runtime_service.execute(
                "rebuild",
                runtime_id,
            )
        except RuntimeOperationConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except RuntimeProvisionerUnavailableError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(
                status_code=404,
                detail="Runtime not found",
            ) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        await record_audit(
            user,
            "runtime.rebuild",
            "runtime",
            runtime_id,
        )
        return await runtime_payload(record)

    @app.post("/api/hub/runtimes/{runtime_id}/stop")
    async def stop_runtime(
        runtime_id: str,
        user: HubUser = Depends(require_admin),
    ) -> dict[str, Any]:
        await require_runtime_access(runtime_id, user)
        try:
            record = await runtime_service.execute(
                "stop",
                runtime_id,
            )
        except RuntimeOperationConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(
                status_code=404,
                detail="Runtime not found",
            ) from exc
        await record_audit(
            user,
            "runtime.stop",
            "runtime",
            runtime_id,
        )
        return await runtime_payload(record)

    @app.post("/api/hub/runtimes/{runtime_id}/disable")
    async def disable_runtime(
        runtime_id: str,
        user: HubUser = Depends(require_admin),
    ) -> dict[str, Any]:
        await require_runtime_access(runtime_id, user)
        try:
            record = await runtime_service.execute(
                "stop",
                runtime_id,
                start_policy=RuntimeStartPolicy.ADMIN_ONLY,
            )
        except RuntimeOperationConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(
                status_code=404,
                detail="Runtime not found",
            ) from exc
        await record_audit(
            user,
            "runtime.disable",
            "runtime",
            runtime_id,
        )
        return await runtime_payload(record)

    @app.delete("/api/hub/runtimes/{runtime_id}", status_code=204)
    async def delete_runtime(
        runtime_id: str,
        user: HubUser = Depends(require_admin),
    ) -> None:
        await require_runtime_access(runtime_id, user)
        try:
            await runtime_service.execute(
                "delete",
                runtime_id,
            )
        except RuntimeOperationConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(
                status_code=404,
                detail="Runtime not found",
            ) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        await record_audit(
            user,
            "runtime.delete",
            "runtime",
            runtime_id,
        )

    @app.get("/api/hub/admin/overview")
    async def operations_overview(
        _: HubUser = Depends(require_admin),
    ) -> dict[str, object]:
        runtime_counts = await run_in_threadpool(
            runtime_service.registry.count_by_state,
        )
        host = await run_in_threadpool(operations.host_metrics)
        recent_events, _ = await run_in_threadpool(
            operations.list_events,
            page=1,
            page_size=5,
        )
        return {
            "runtime_counts": runtime_counts,
            "total_runtimes": sum(runtime_counts.values()),
            "total_users": await run_in_threadpool(hub_auth.user_count),
            "runtime_available": runtime_service.runtime_available(),
            "host": host,
            "recent_events": recent_events,
        }

    @app.get("/api/hub/admin/audit")
    async def list_audit_events(
        _: HubUser = Depends(require_admin),
        page: int = Query(default=1, ge=1),
        page_size: int = Query(default=20, ge=1, le=100),
        query: str | None = Query(default=None, alias="q", max_length=128),
        action: str | None = Query(default=None, max_length=128),
        outcome: str | None = Query(default=None, max_length=32),
    ) -> dict[str, object]:
        events, total = await run_in_threadpool(
            operations.list_events,
            page=page,
            page_size=page_size,
            query=query,
            action=action,
            outcome=outcome,
        )
        return _page_payload(events, page, page_size, total)

    enterprise_check_lock = asyncio.Lock()

    @app.get("/api/hub/admin/enterprise/traffic")
    async def enterprise_traffic(
        response: Response,
        days: int = Query(default=7, ge=1, le=30),
        _: HubUser = Depends(require_admin),
    ) -> dict:
        response.headers["Cache-Control"] = "private, no-store"
        return await run_in_threadpool(operations.enterprise_traffic, days, datetime.now(timezone.utc))

    @app.get("/api/hub/admin/enterprise/queries/{query_id}")
    async def enterprise_query_diagnostics(
        response: Response,
        query_id: str = RoutePath(pattern=QUERY_ID_PATTERN),
        _: HubUser = Depends(require_admin),
    ) -> dict:
        result = await run_in_threadpool(
            operations.enterprise_query_diagnostics, query_id,
        )
        if result is None:
            raise HTTPException(404, "Query receipt not found")
        response.headers["Cache-Control"] = "private, no-store"
        return result

    @app.post("/api/hub/admin/enterprise/check")
    async def enterprise_check(
        response: Response,
        _: HubUser = Depends(require_admin),
        session: HubSession = Depends(require_session),
    ) -> dict:
        if enterprise_check_lock.locked():
            raise HTTPException(429, "An enterprise check is already running")
        response.headers["Cache-Control"] = "private, no-store"
        async with enterprise_check_lock:
            return await check_enterprise(enterprise, session)

    @app.get(
        "/api/hub/oauth/callback/{runtime_id}/{callback_route:path}",
        include_in_schema=False,
    )
    async def oauth_callback_relay(
        runtime_id: str,
        callback_route: str,
        request: Request,
    ) -> Response:
        callback_path = runtime_oauth_callback_path(callback_route)
        if callback_path is None:
            raise HTTPException(
                status_code=404,
                detail="OAuth callback route is invalid",
            )
        try:
            record = await run_in_threadpool(
                runtime_service.status,
                runtime_id,
            )
        except KeyError as exc:
            raise HTTPException(
                status_code=404,
                detail="OAuth callback runtime is unavailable",
            ) from exc
        if record.state != RuntimeState.RUNNING:
            raise HTTPException(
                status_code=503,
                detail="OAuth callback runtime is not running",
            )
        target = runtime_url(
            record,
            scheme="http",
            path=callback_path,
            query=request.url.query.encode("utf-8"),
        )
        internal_token = await run_in_threadpool(
            credential_vault.get_runtime_secret,
            tenant_id=record.tenant_id,
            runtime_id=record.runtime_id,
            name="QWENPAW_RUNTIME_INTERNAL_TOKEN",
        )
        if internal_token is None:
            raise HTTPException(
                status_code=503,
                detail="Personal runtime boundary token is unavailable",
            )
        try:
            async with httpx.AsyncClient(
                transport=proxy_transport,
            ) as client:
                upstream = await client.get(
                    target,
                    headers={
                        "X-QwenPaw-Runtime-Token": internal_token,
                    },
                )
        except httpx.HTTPError as exc:
            raise HTTPException(
                status_code=502,
                detail=f"Personal QwenPaw is unavailable: {exc}",
            ) from exc
        excluded_headers = {
            "connection",
            "content-length",
            "transfer-encoding",
        }
        response_headers = {
            name: value
            for name, value in upstream.headers.items()
            if name.lower() not in excluded_headers
        }
        return Response(
            content=upstream.content,
            status_code=upstream.status_code,
            headers=response_headers,
        )

    @app.delete("/api/hub/pawapps/sessions", status_code=204)
    async def clear_pawapp_sessions(request: Request) -> Response:
        response = Response(status_code=204)
        clear_sessions(request, response)
        return response

    @app.post("/api/hub/pawapps/{app_id}/session")
    async def prepare_pawapp_session(
        app_id: str,
        request: Request,
        session: HubSession = Depends(require_session),
    ) -> Response:
        validate_app_id(app_id)
        user = session.user
        record = await ensure_personal_runtime(user)
        internal_token = await run_in_threadpool(
            credential_vault.get_runtime_secret,
            tenant_id=record.tenant_id,
            runtime_id=record.runtime_id,
            name="QWENPAW_RUNTIME_INTERNAL_TOKEN",
        )
        if not internal_token:
            raise HTTPException(
                status_code=503,
                detail="Runtime boundary token unavailable",
            )
        async with httpx.AsyncClient(
            transport=proxy_transport,
            trust_env=False,
        ) as client:
            upstream = await client.get(
                runtime_url(
                    record,
                    scheme="http",
                    path=f"/api/pawapps/{app_id}",
                ),
                headers={"X-QwenPaw-Runtime-Token": internal_token},
                timeout=10,
            )
        if upstream.status_code != 200:
            raise HTTPException(
                status_code=upstream.status_code,
                detail="PawApp is unavailable",
            )
        if upstream.json().get("id") != app_id:
            raise HTTPException(status_code=502, detail="Invalid PawApp")
        expires_in = SESSION_SECONDS
        parent_expires_at = session.directory_expires_at
        if parent_expires_at is not None:
            expires_in = min(expires_in, parent_expires_at - int(time.time()))
        response = JSONResponse({"expires_in": expires_in})
        issue_session(
            hub_auth,
            user,
            record,
            app_id,
            response,
            secure=request.url.scheme == "https",
            prefixes=upstream.json().get("browser_prefixes", []),
            parent_expires_at=parent_expires_at,
        )
        return response

    mount_platform_routes(
        app,
        platform_connections,
        require_user,
        ensure_personal_runtime,
    )
    if projects is not None:
        app.include_router(project_router(projects, require_user, require_admin))
    if delivery_groups is not None and enterprise is not None:
        app.include_router(delivery_router(delivery_groups, require_user, require_admin))
        if "gitlab" in enterprise.endpoints:
            app.include_router(
                delivery_gitlab_router(delivery_groups.delivery, enterprise, require_session),
            )
    if skills is not None:
        app.include_router(project_skill_router(skills, require_admin))
    if history is not None and enterprise is not None:
        app.include_router(history_router(
            history, enterprise, hub_auth, model_catalog, require_session,
        ))

    @app.post(f"/api/{QUERY_PATH}", include_in_schema=False)
    async def employee_enterprise_query(
        request: Request,
        session: HubSession = Depends(require_session),
        project_id: str | None = Query(default=None, pattern=QUERY_ID_PATTERN),
        project_session_id: str | None = Query(default=None, pattern=QUERY_ID_PATTERN),
        archive: Literal["true"] | None = None,
    ) -> Response:
        started_at = time.monotonic()
        query_id = uuid4().hex
        request.state.enterprise_query_id = query_id
        request.state.enterprise_query_phase = "admission"
        request.state.enterprise_query_started_at = started_at
        project_requested = any(
            value is not None for value in (project_id, project_session_id, archive)
        )
        project_turn = None
        archive_started = False
        response_headers = {
            QUERY_ID_HEADER: query_id,
            "Cache-Control": "private, no-store",
        }
        status = 500
        try:
            if project_requested:
                if project_id is None or project_session_id is None:
                    raise HTTPException(422, "Select a project and a project session")
                if projects is None:
                    raise HTTPException(404, "Project workspaces are unavailable")
                project_turn = await run_in_threadpool(
                    projects.turn, session.user.user_id, project_id, project_session_id,
                )
                request.state.enterprise_project_turn = project_turn
                if archive is not None:
                    if history is None:
                        raise HTTPException(404, "Project history is unavailable")
                    config = app.state.hub_config.control_plane.proxy
                    body = await _archive_question(
                        request,
                        config.max_request_size_bytes,
                        config.request_idle_timeout_seconds,
                    )
                    if body.agent_id != project_turn.agent_id:
                        raise HTTPException(
                            403, "Personal agent does not match the project session",
                        )
                    await run_in_threadpool(
                        history.begin, project_turn, query_id, body.question,
                    )
                    archive_started = True
                    request.state.enterprise_archive_body = body.model_dump_json().encode()
            response = await personal_runtime_proxy(
                QUERY_PATH, request, session,
            )
            status = response.status_code
            response.headers.update(response_headers)
            return response
        except HTTPException as error:
            status = error.status_code
            error.headers = {**(error.headers or {}), **response_headers}
            raise
        except (DirectoryUnavailable, HubDatabaseBusyError) as error:
            status = 503
            raise HTTPException(
                503, "Employee verification unavailable", headers=response_headers,
            ) from error
        except ClientDisconnect:
            status = 499
            return Response(status_code=499, headers=response_headers)
        except asyncio.CancelledError:
            status = 499
            raise
        except Exception as error:  # pylint: disable=broad-except
            logging.getLogger(__name__).warning(
                "Enterprise query failed (%s)", type(error).__name__,
            )
            raise HTTPException(
                500, "Enterprise query failed", headers=response_headers,
            ) from error
        finally:
            duration_ms = round((time.monotonic() - started_at) * 1000)
            if project_turn is not None and projects is not None and not 200 <= status < 300:
                try:
                    if archive_started and history is not None:
                        await run_in_threadpool(history.abandon, query_id)
                    await run_in_threadpool(projects.record, project_turn, query_id, status, duration_ms)
                except HTTPException:
                    # A deleted or revoked session has no employee-visible receipt.
                    pass
                except Exception:  # pylint: disable=broad-except
                    logging.getLogger(__name__).warning("Project query receipt could not be persisted")
            await audit_enterprise_query(
                operations, session.user, query_id, status,
                phase=request.state.enterprise_query_phase,
                duration_ms=duration_ms,
                project_scoped=project_requested,
                skill=project_turn.skill.choice if project_turn is not None and project_turn.skill is not None else None,
            )

    @app.api_route(
        "/api/{path:path}",
        methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"],
        include_in_schema=False,
    )
    async def personal_runtime_proxy(
        path: str,
        request: Request,
        session: HubSession = Depends(require_personal_runtime_session),
    ) -> Response:
        if _reserved_project_route(path) or path == QUERY_CONTRACT_PATH or path.startswith("remote-access/") or (
            f"/api/{path}" == TOOL_PATH
            or f"/api/{path}".startswith(f"{TOOL_PATH}/")
        ):
            raise HTTPException(
                status_code=404,
                detail="Unknown Hub operation",
            )
        require_model_route(path, request.method)
        app_session = getattr(request.state, "pawapp_session", None)
        query_id = getattr(request.state, "enterprise_query_id", None)
        project_turn = getattr(request.state, "enterprise_project_turn", None)
        skill = project_turn.skill if project_turn is not None else None
        archive_body = getattr(request.state, "enterprise_archive_body", None)
        if path == QUERY_PATH and (
            app_session is not None
            or query_id is None
            or enterprise is None
            or not enterprise.settings.chat_tools_enabled
        ):
            raise HTTPException(404, "Enterprise query is unavailable")
        managed_access = (
            enterprise
            if query_id is not None
            and enterprise is not None
            and enterprise.settings.chat_model_id is not None
            else None
        )
        if managed_access is not None:
            await run_in_threadpool(
                require_enterprise_model,
                managed_access,
                model_catalog,
                session.user.user_id,
            )
        if query_id is not None:
            request.state.enterprise_query_phase = "runtime_start"
        record = await ensure_personal_runtime(session.user)
        require_session_runtime(request, record)
        if query_id is not None:
            request.state.enterprise_query_phase = "forward"
        target = runtime_url(
            record,
            scheme="http",
            path=f"/api/{path}",
            query=b"" if project_turn is not None else request.url.query.encode("utf-8"),
        )
        proxy_config = app.state.hub_config.control_plane.proxy
        content_length = request.headers.get("content-length")
        if content_length is not None:
            try:
                declared_size = int(content_length)
            except ValueError:
                declared_size = 0
            if declared_size > proxy_config.max_request_size_bytes:
                raise HTTPException(
                    status_code=413,
                    detail=(
                        f"Request body exceeds the configured "
                        f"{proxy_config.max_request_size_mb} MiB limit"
                    ),
                )
        internal_token = await run_in_threadpool(
            credential_vault.get_runtime_secret,
            tenant_id=record.tenant_id,
            runtime_id=record.runtime_id,
            name="QWENPAW_RUNTIME_INTERNAL_TOKEN",
        )
        if internal_token is None:
            raise HTTPException(
                status_code=503,
                detail="Personal runtime boundary token is unavailable",
            )

        excluded_request_headers = {
            "authorization",
            "cookie",
            PAWAPP_SCOPE_HEADER.lower(),
            "x-qwenpaw-runtime-token",
            "connection",
            "content-length",
            "host",
            HUB_OAUTH_CALLBACK_URL_HEADER.lower(),
            TURN_HEADER.lower(),
            QUERY_ID_HEADER.lower(),
        }
        headers = {
            name: value
            for name, value in request.headers.items()
            if name.lower() not in excluded_request_headers
        }
        headers["X-QwenPaw-Runtime-Token"] = internal_token
        if skill is not None or archive_body is not None:
            headers["accept-encoding"] = "identity"
        if archive_body is not None:
            headers.pop("content-encoding", None)
            headers["content-type"] = "application/json"
        if app_session is not None:
            headers[PAWAPP_SCOPE_HEADER] = quote(str(app_session["app"]), safe="")
        elif (
            request.method == "POST"
            and path == QUERY_PATH
            and query_id is not None
            and enterprise is not None
        ):
            headers[TURN_HEADER] = await run_in_threadpool(
                issue_enterprise_turn,
                enterprise,
                hub_auth,
                session,
                record,
                query_id,
                project_turn,
                archive=archive_body is not None,
            )
        callback_route = oauth_callback_route(request.method, path)
        if callback_route:
            public_base_url = (
                app.state.hub_config.control_plane.public_base_url
                or str(request.base_url).rstrip("/")
            )
            headers[HUB_OAUTH_CALLBACK_URL_HEADER] = (
                f"{public_base_url}/api/hub/oauth/callback/"
                f"{record.runtime_id}/{callback_route}"
            )
        timeout = httpx.Timeout(
            connect=proxy_config.connect_timeout_seconds,
            read=None,
            write=proxy_config.request_idle_timeout_seconds,
            pool=proxy_config.connect_timeout_seconds,
        )
        loop = asyncio.get_running_loop()
        expires_at = session.directory_expires_at
        deadline = None
        if expires_at is not None:
            remaining = expires_at - time.time()
            if remaining <= 0:
                raise HTTPException(status_code=401, detail="Not authenticated")
            deadline = loop.time() + remaining
        session_timeout = asyncio.timeout_at(deadline)
        client = httpx.AsyncClient(
            timeout=timeout,
            transport=proxy_transport,
        )
        request_complete = asyncio.Event()
        project_answer = None
        try:
            if archive_body is None:
                request_body = limited_request_stream(
                    request.stream(),
                    max_bytes=proxy_config.max_request_size_bytes,
                    idle_timeout_seconds=proxy_config.request_idle_timeout_seconds,
                    completion_event=request_complete,
                )
            else:
                request_body = archive_body
                request_complete.set()
            upstream_request = client.build_request(
                request.method,
                target,
                headers=headers,
                content=request_body,
            )
            async with session_timeout:
                if managed_access is not None:
                    contract_url = runtime_url(
                        record,
                        scheme="http",
                        path=f"/api/{QUERY_CONTRACT_PATH}",
                    )
                    async with client.stream(
                        "GET",
                        contract_url,
                        timeout=5,
                        headers={"X-QwenPaw-Runtime-Token": internal_token},
                    ) as contract:
                        if (
                            contract.status_code != 204
                            or contract.headers.get(QUERY_CONTRACT_HEADER)
                            != MANAGED_QUERY_CONTRACT
                        ):
                            raise HTTPException(
                                503,
                                "Update the personal runtime for managed enterprise queries",
                            )
                        if (
                            project_turn is not None
                            and contract.headers.get(PROJECT_CONTRACT_HEADER) != PROJECT_QUERY_CONTRACT
                        ):
                            raise HTTPException(503, "Update the personal runtime for project workspaces")
                        if (
                            skill is not None
                            and contract.headers.get(SKILL_CONTRACT_HEADER) != PROJECT_SKILL_CONTRACT
                        ):
                            raise HTTPException(503, "Update the personal runtime for project skills")
                upstream = await send_with_response_header_timeout(
                    client,
                    upstream_request,
                    request_complete=request_complete,
                    timeout_seconds=(proxy_config.response_header_timeout_seconds),
                )
                if (archive_body is not None or skill is not None) and upstream.is_success:
                    try:
                        project_answer = await _bounded_project_answer(upstream)
                    finally:
                        await upstream.aclose()
        except ClientDisconnect:
            await client.aclose()
            # The caller is gone; end the proxy without an ASGI error.
            return Response(status_code=499)
        except ProxyRequestTooLargeError as exc:
            await client.aclose()
            raise HTTPException(
                status_code=413,
                detail=(
                    f"Request body exceeds the configured "
                    f"{proxy_config.max_request_size_mb} MiB limit"
                ),
            ) from exc
        except ProxyRequestIdleTimeoutError as exc:
            await client.aclose()
            raise HTTPException(
                status_code=408,
                detail="Request body upload timed out",
            ) from exc
        except TimeoutError as exc:
            await client.aclose()
            if session_timeout.expired():
                raise HTTPException(
                    status_code=401, detail="Not authenticated",
                ) from exc
            raise HTTPException(
                status_code=504,
                detail="Personal runtime response headers timed out",
            ) from exc
        except httpx.TimeoutException as exc:
            await client.aclose()
            raise HTTPException(
                status_code=504,
                detail="Personal runtime proxy request timed out",
            ) from exc
        except httpx.HTTPError as exc:
            await client.aclose()
            raise HTTPException(
                status_code=502,
                detail=f"Personal QwenPaw is unavailable: {exc}",
            ) from exc
        except BaseException:
            await client.aclose()
            raise

        if query_id is not None:
            request.state.enterprise_query_phase = "runtime_response"
        if query_id is not None and upstream.is_success:
            request.state.enterprise_query_phase = "session_recheck"
            try:
                current = await run_in_threadpool(hub_auth.refresh_session, session)
                if current is None:
                    raise HTTPException(401, "Employee session is no longer active")
                if managed_access is not None:
                    await run_in_threadpool(
                        require_enterprise_model,
                        managed_access,
                        model_catalog,
                        current.user.user_id,
                    )
                if project_turn is not None and projects is not None:
                    duration = round(
                        (time.monotonic() - request.state.enterprise_query_started_at) * 1000,
                    )
                    if archive_body is not None and project_answer is not None and history is not None:
                        await run_in_threadpool(
                            history.finish,
                            project_turn,
                            query_id,
                            project_answer.answer,
                            duration,
                        )
                    else:
                        await run_in_threadpool(
                            projects.record,
                            project_turn,
                            query_id,
                            upstream.status_code,
                            duration,
                        )
            except BaseException:
                try:
                    await upstream.aclose()
                finally:
                    await client.aclose()
                raise
            request.state.enterprise_query_phase = "completed"
        if project_answer is not None:
            await client.aclose()
            return JSONResponse(project_answer.model_dump())

        excluded_response_headers = {
            "connection",
            "keep-alive",
            "proxy-authenticate",
            "proxy-authorization",
            "te",
            "trailers",
            "transfer-encoding",
            "upgrade",
        }
        response_headers = {
            name: value
            for name, value in upstream.headers.items()
            if name.lower() not in excluded_response_headers
        }

        # Personal runtime URLs are reused when the browser changes account.
        response_headers["cache-control"] = "private, no-store"

        async def stream_upstream() -> AsyncIterator[bytes]:
            body = upstream.aiter_raw()
            try:
                # Let length-delimited downloads finish as a complete HTTP
                # representation. Unbounded streams end with the AD grant.
                if deadline is None or "content-length" in response_headers:
                    async for chunk in body:
                        yield chunk
                    return
                async with aclosing(
                    stream_until_session_end(
                        body,
                        deadline=deadline,
                        wait_for_end=(
                            lambda: wait_for_directory_session_end(session)
                        ) if session.directory_checked_until is not None else None,
                    ),
                ) as stream:
                    async for chunk in stream:
                        yield chunk
            finally:
                await upstream.aclose()
                await client.aclose()

        return StreamingResponse(
            stream_upstream(),
            status_code=upstream.status_code,
            headers=response_headers,
        )

    @app.websocket("/api/{path:path}")
    async def personal_runtime_websocket_proxy(
        websocket: WebSocket,
        path: str,
    ) -> None:
        if _reserved_project_route(path):
            await websocket.close(code=1008)
            return
        authorization = websocket.headers.get("authorization", "")
        prefix = "Bearer "
        token = (
            authorization[len(prefix) :]
            if authorization.startswith(prefix)
            else ""
        )
        if not token:
            await websocket.close(code=4401)
            return
        try:
            session = await run_in_threadpool(hub_auth.verify_session, token)
        except (DirectoryUnavailable, HubDatabaseBusyError):
            await websocket.close(code=1013)
            return
        if session is None:
            await websocket.close(code=4401)
            return
        try:
            record = await ensure_personal_runtime(session.user)
            target = runtime_url(
                record,
                scheme="ws",
                path=f"/api/{path}",
                query=websocket.url.query.encode("utf-8"),
            )
            proxy_config = app.state.hub_config.control_plane.proxy
            internal_token = await run_in_threadpool(
                credential_vault.get_runtime_secret,
                tenant_id=record.tenant_id,
                runtime_id=record.runtime_id,
                name="QWENPAW_RUNTIME_INTERNAL_TOKEN",
            )
            if internal_token is None:
                await websocket.close(code=1013)
                return
            await websocket_proxy.relay_websocket(
                websocket,
                str(target),
                headers={
                    "X-QwenPaw-Runtime-Token": internal_token,
                },
                max_size=(proxy_config.websocket_max_message_size_bytes),
                expires_at=session.directory_expires_at,
                wait_for_end=(
                    lambda: wait_for_directory_session_end(session)
                ) if session.directory_checked_until is not None else None,
            )
        except Exception:  # pylint: disable=broad-exception-caught
            logging.exception("Personal runtime WebSocket proxy failed")
            try:
                await websocket.close(code=1013)
            except RuntimeError:
                return

    static_dir = resolve_console_static_dir()
    assets_dir = static_dir / "assets"
    if assets_dir.is_dir():
        app.mount(
            "/assets",
            CompressedStaticFiles(directory=assets_dir),
            name="assets",
        )

    @app.get("/{path:path}", include_in_schema=False)
    async def hub_console(path: str) -> Response:
        if path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not found")
        requested, index_file = await run_in_threadpool(
            resolve_console_response,
            static_dir,
            path,
        )
        if requested is not None:
            return FileResponse(requested)
        if index_file is not None:
            return FileResponse(
                index_file,
                headers={
                    "Cache-Control": "no-cache, no-store, must-revalidate",
                },
            )
        return JSONResponse(
            {
                "message": (
                    "QwenPaw Hub is running, but Console assets are "
                    "unavailable. "
                    "Run `npm ci && npm run build` in the console directory."
                ),
            },
        )

    return app


def _runtime_payload(
    service: RuntimeService,
    record: Any,
    *,
    owner: HubUser | None,
) -> dict[str, Any]:
    payload = record.to_dict()
    payload["owner_username"] = owner.username if owner else None
    payload["owner_role"] = owner.role if owner else None
    payload["endpoint"] = (
        f"http://{record.host}:{record.port}" if record.port else ""
    )
    payload["security_level"] = service.security_level(record.provisioner)
    return payload


def _page_payload(
    items: list[Any],
    page: int,
    page_size: int,
    total: int,
) -> dict[str, object]:
    """Return the shared Hub pagination envelope."""
    return {
        "items": items,
        "page": page,
        "page_size": page_size,
        "total": total,
        "pages": max(1, (total + page_size - 1) // page_size),
    }


def run_hub_app(
    *,
    host: str,
    port: int,
    log_level: str,
    config_path: Path | None = None,
    force_public: bool = False,
) -> None:
    """Run the QwenPaw Hub control plane with safe public-bind defaults."""
    public_bind = not is_loopback_host(host)
    if public_bind and not force_public:
        raise ValueError(
            "QwenPaw Hub refuses a non-loopback host by default. "
            "Use --force-public after configuring administrator access.",
        )
    root_dir = get_hub_root()
    hub_config = HubConfigStore(
        root_dir / "control.db",
    ).resolve(config_path, available_provisioners={"local", "docker"})
    if public_bind:
        database_path = root_dir / "control.db"
        credential_vault = TenantCredentialVault(
            database_path,
            root_dir / "secrets" / ".vault_key",
        )
        hub_auth = HubAuthService(database_path, credential_vault)
        if hub_auth.directory_managed:
            ActiveDirectory.validate_public_configuration()
        elif not hub_auth.has_enabled_admin():
            raise ValueError(
                "Public Hub binding requires an initialized, enabled "
                "administrator. Start on loopback first and create the "
                "administrator account.",
            )
        if not hub_config.control_plane.public_base_url:
            raise ValueError(
                "Public Hub binding requires "
                "control_plane.public_base_url in the Hub config.",
            )
        warning = (
            "QwenPaw Hub is accepting network connections at "
            f"{host}:{port}. --force-public does not provide TLS. "
            "Use a trusted network or a TLS reverse proxy."
        )
        logging.getLogger(__name__).warning("%s", warning)
    uvicorn.run(
        create_hub_app(
            hub_config=hub_config,
            root_dir=root_dir,
            public_bind=public_bind,
        ),
        host=host,
        port=port,
        workers=1,
        log_level=log_level,
        timeout_graceful_shutdown=10,
    )
