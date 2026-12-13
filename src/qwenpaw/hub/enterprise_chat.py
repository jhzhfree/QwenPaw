"""Authorize each read against the originating employee and runtime."""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass
from functools import partial

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, ConfigDict
from starlette.concurrency import run_in_threadpool

from ..enterprise_chat import (
    MAX_TOOL_RESULT_BYTES,
    QUERY_ID_PATTERN,
    TOOL_PATH,
    TURN_HEADER,
    TURN_PURPOSE,
    TURN_TTL_SECONDS,
)
from .ad_auth import DirectoryUnavailable
from .auth import HubAuthService, HubDatabaseBusyError, HubSession
from .enterprise import EnterpriseAccess, JiraQuery, KnowledgeQuery, OrderId
from .enterprise_projects import ProjectStore, ProjectTurn
from .gitlab import (
    GitLabMergeDetailQuery,
    GitLabMergeRequestQuery,
    GitLabPipelineQuery,
    GitLabProjectQuery,
)
from .query_telemetry import ReadService, audit_enterprise_query
from .model_service.catalog import ModelCatalog
from .models import RuntimeRecord
from .operations import HubOperationsStore


class WorkOrderQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: OrderId


@dataclass(frozen=True)
class _AuthorizedRead:
    session: HubSession
    query_id: str
    project: ProjectTurn | None

    def require_resource(self, service: str, resource: str) -> None:
        if (
            self.project is not None
            and not self.project.grant.resources.allows(service, resource)
        ):
            raise HTTPException(403, "Resource unavailable in this project")


def _services(access: EnterpriseAccess) -> list[str]:
    return (["knowledge"] if access.knowledge else []) + list(access.endpoints)


def require_enterprise_model(
    access: EnterpriseAccess,
    catalog: ModelCatalog,
    user_id: str,
) -> None:
    model_id = access.settings.chat_model_id
    if model_id is None:
        return
    try:
        _, model, _ = catalog.resolve(user_id, model_id)
        if model.get("supports_tool_calling") is False:
            raise PermissionError(
                "This model does not support enterprise tools"
            )
    except PermissionError as error:
        raise HTTPException(
            403,
            "Organization model is unavailable for this employee",
        ) from error


def issue_enterprise_turn(
    access: EnterpriseAccess,
    auth: HubAuthService,
    session: HubSession,
    record: RuntimeRecord,
    query_id: str,
    project: ProjectTurn | None = None,
) -> str:
    user = session.user
    services = _services(access)
    project_claim = {}
    if project is not None:
        services = [
            service
            for service in services
            if getattr(project.grant.resources, service)
        ]
        if not services:
            raise HTTPException(
                403, "No enterprise services are available in this project"
            )
        project_claim["project"] = project.claim()
    return auth.sign_token_payload(
        {
            "purpose": TURN_PURPOSE,
            "sub": user.user_id,
            "auth_source": user.auth_source,
            "ver": user.token_version,
            "runtime_id": record.runtime_id,
            "services": services,
            "model_id": access.settings.chat_model_id,
            "jti": query_id,
            "exp": min(
                session.expires_at, int(time.time()) + TURN_TTL_SECONDS
            ),
            **project_claim,
        },
    )


def _bounded_result(result: dict) -> dict:
    encoded = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
    if len(encoded.encode()) <= MAX_TOOL_RESULT_BYTES:
        return result
    return {"error": "The enterprise result is too large. Narrow your query."}


def enterprise_chat_router(
    access: EnterpriseAccess,
    auth: HubAuthService,
    catalog: ModelCatalog,
    operations: HubOperationsStore,
    projects: ProjectStore | None = None,
) -> APIRouter:
    router = APIRouter(prefix=TOOL_PATH)

    def require_turn(
        service: ReadService | None,
        authorization: str = Header(default=""),
        turn: str = Header(default="", alias=TURN_HEADER),
    ) -> _AuthorizedRead:
        if not authorization.startswith("Bearer ") or not turn:
            raise HTTPException(401, "Enterprise chat authentication required")
        try:
            identity = catalog.authenticate(authorization[7:])
        except PermissionError as error:
            raise HTTPException(401, "Invalid runtime credential") from error
        claims = auth.read_token_payload(turn)
        if (
            claims is None
            or claims.get("purpose") != TURN_PURPOSE
            or claims.get("runtime_id") != identity["runtime_id"]
            or claims.get("sub") != identity["user_id"]
            or claims.get("model_id") != access.settings.chat_model_id
        ):
            raise HTTPException(
                401, "Invalid or expired enterprise chat grant"
            )
        try:
            session = auth.session_from_payload(claims)
        except (DirectoryUnavailable, HubDatabaseBusyError) as error:
            raise HTTPException(
                503,
                "Employee verification unavailable",
            ) from error
        if session is None:
            raise HTTPException(401, "Employee session is no longer active")
        if service is not None and (
            service not in claims.get("services", [])
            or service not in _services(access)
        ):
            raise HTTPException(403, "Enterprise chat tool is unavailable")
        query_id = claims.get("jti")
        if not isinstance(query_id, str) or not re.fullmatch(
            QUERY_ID_PATTERN, query_id
        ):
            raise HTTPException(401, "Invalid enterprise query grant")
        require_enterprise_model(access, catalog, session.user.user_id)
        project = None
        if "project" in claims:
            claim = claims["project"]
            if (
                projects is None
                or not isinstance(claim, dict)
                or any(
                    not isinstance(claim.get(key), str)
                    or not re.fullmatch(QUERY_ID_PATTERN, claim[key])
                    for key in ("id", "membership", "policy", "session")
                )
            ):
                raise HTTPException(
                    403, "Project authorization is unavailable"
                )
            project = projects.turn(
                session.user.user_id, claim["id"], claim["session"]
            )
            if claim != project.claim() or (
                service is not None
                and not getattr(project.grant.resources, service)
            ):
                raise HTTPException(403, "Project authorization has changed")
        return _AuthorizedRead(session, query_id, project)

    async def read(authority: _AuthorizedRead, service: str, result):
        started_at = time.monotonic()
        status = 502
        try:
            data = _bounded_result(await result)
            if authority.project is not None and projects is not None:
                await run_in_threadpool(
                    projects.assert_current, authority.project
                )
            if data.get("code") == "ASSET_UNAVAILABLE":
                status = 403
            elif data.get("error"):
                status = 422
            elif data.get("code") or not data:
                status = 502
            else:
                status = 200
            return data
        except HTTPException as error:
            status = error.status_code
            raise
        except asyncio.CancelledError:
            status = 499
            raise
        finally:
            await audit_enterprise_query(
                operations,
                authority.session.user,
                authority.query_id,
                status,
                service=service,
                duration_ms=round((time.monotonic() - started_at) * 1000),
                project_scoped=authority.project is not None,
            )

    @router.get("/project-context")
    def project_context(
        response: Response,
        authority: _AuthorizedRead = Depends(partial(require_turn, None)),
    ):
        if projects is None or authority.project is None:
            raise HTTPException(404, "Project context unavailable")
        response.headers["Cache-Control"] = "private, no-store"
        return {"note": projects.note(authority.project)["text"]}

    @router.post("/knowledge")
    async def knowledge(
        body: KnowledgeQuery,
        authority: _AuthorizedRead = Depends(
            partial(require_turn, "knowledge")
        ),
    ):
        bases = None
        if authority.project is not None:
            if body.base is not None:
                authority.require_resource("knowledge", body.base)
            bases = frozenset(authority.project.grant.resources.knowledge)
        return await read(
            authority,
            "knowledge",
            access.search(
                authority.session,
                body,
                restricted_bases=bases,
            ),
        )

    @router.post("/jira")
    async def jira(
        body: JiraQuery,
        authority: _AuthorizedRead = Depends(partial(require_turn, "jira")),
    ):
        authority.require_resource("jira", body.project)
        return await read(
            authority, "jira", access.query_jira(authority.session, body)
        )

    @router.post("/oa")
    async def oa(
        body: WorkOrderQuery,
        authority: _AuthorizedRead = Depends(partial(require_turn, "oa")),
    ):
        authority.require_resource("oa", body.order_id)
        return await read(
            authority,
            "oa",
            access.tool(
                authority.session,
                "oa",
                "get_oa_work_order",
                {"asset_id": body.order_id},
            ),
        )

    @router.post("/gitlab/project")
    async def gitlab_project(
        body: GitLabProjectQuery,
        authority: _AuthorizedRead = Depends(partial(require_turn, "gitlab")),
    ):
        authority.require_resource("gitlab", body.project)

        async def project():
            return (
                await access.gitlab_project(authority.session, body.project)
            ).model_dump(mode="json")

        return await read(authority, "gitlab", project())

    @router.post("/gitlab/merge-requests")
    async def gitlab_merge_requests(
        body: GitLabMergeRequestQuery,
        authority: _AuthorizedRead = Depends(partial(require_turn, "gitlab")),
    ):
        authority.require_resource("gitlab", body.project)

        async def page():
            return (
                await access.gitlab_merge_requests(authority.session, body)
            ).model_dump(mode="json")

        return await read(authority, "gitlab", page())

    @router.post("/gitlab/merge-request")
    async def gitlab_merge_detail(
        body: GitLabMergeDetailQuery,
        authority: _AuthorizedRead = Depends(partial(require_turn, "gitlab")),
    ):
        authority.require_resource("gitlab", body.project)

        async def detail():
            result = await access.gitlab_merge_detail(
                authority.session, body.project, body.iid
            )
            return result.model_dump(mode="json")

        return await read(authority, "gitlab", detail())

    @router.post("/gitlab/pipelines")
    async def gitlab_pipelines(
        body: GitLabPipelineQuery,
        authority: _AuthorizedRead = Depends(partial(require_turn, "gitlab")),
    ):
        authority.require_resource("gitlab", body.project)

        async def page():
            return (
                await access.gitlab_pipelines(authority.session, body)
            ).model_dump(mode="json")

        return await read(authority, "gitlab", page())

    return router
