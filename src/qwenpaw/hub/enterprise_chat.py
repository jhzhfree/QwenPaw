# -*- coding: utf-8 -*-
"""Authorize each read against the originating employee and runtime."""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass
from functools import partial

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from ..enterprise_chat import (
    QUERY_ID_PATTERN,
    ReadOperation,
    TOOL_PATH,
    TURN_HEADER,
    TURN_PURPOSE,
    TURN_TTL_SECONDS,
)
from .ad_auth import DirectoryUnavailable
from .auth import HubAuthService, HubDatabaseBusyError, HubSession
from .enterprise import EnterpriseAccess, JiraQuery, JiraSearch, KnowledgeQuery
from .enterprise_projects import ProjectStore, ProjectTurn
from .enterprise_reads import (
    JiraProjectDiscovery,
    WorkOrderQuery,
    read_enterprise_data,
    read_status,
    result_digest,
)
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
from .project_history import ProjectHistoryStore, ReadEvidence


@dataclass(frozen=True)
class _AuthorizedRead:
    session: HubSession
    query_id: str
    project: ProjectTurn | None
    archive: bool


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
                "This model does not support enterprise tools",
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
    *,
    archive: bool = False,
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
                403,
                "No enterprise services are available in this project",
            )
        project_claim["project"] = project.claim()
        if project.skill is not None:
            permitted = {
                op.split("/", 1)[0] for op in project.skill.operations
            }
            services = [
                service for service in services if service in permitted
            ]
            project_claim["operations"] = list(project.skill.operations)
        if archive:
            project_claim["archive"] = True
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
                session.expires_at,
                int(time.time()) + TURN_TTL_SECONDS,
            ),
            **project_claim,
        },
    )


def enterprise_chat_router(
    access: EnterpriseAccess,
    auth: HubAuthService,
    catalog: ModelCatalog,
    operations: HubOperationsStore,
    projects: ProjectStore | None = None,
    history: ProjectHistoryStore | None = None,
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
                401,
                "Invalid or expired enterprise chat grant",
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
        services = claims.get("services", [])
        if service is not None and (
            not isinstance(services, list)
            or service not in services
            or service not in _services(access)
        ):
            raise HTTPException(403, "Enterprise chat tool is unavailable")
        query_id = claims.get("jti")
        if not isinstance(query_id, str) or not re.fullmatch(
            QUERY_ID_PATTERN,
            query_id,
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
                    403,
                    "Project authorization is unavailable",
                )
            project = projects.turn(
                session.user.user_id,
                claim["id"],
                claim["session"],
            )
            if claim != project.claim() or (
                service is not None
                and not getattr(project.grant.resources, service)
            ):
                raise HTTPException(403, "Project authorization has changed")
            if project.skill is not None and claims.get("operations") != list(
                project.skill.operations,
            ):
                raise HTTPException(
                    403,
                    "Project skill authorization has changed",
                )
        archive = claims.get("archive") is True
        if archive and (history is None or project is None):
            raise HTTPException(403, "Project history is unavailable")
        return _AuthorizedRead(session, query_id, project, archive)

    async def read(
        authority: _AuthorizedRead,
        operation: ReadOperation,
        body: BaseModel,
    ):
        started_at = time.monotonic()
        status = 502
        try:
            arguments = body.model_dump(mode="json")
            data = await read_enterprise_data(
                access,
                authority.session,
                operation,
                arguments,
                authority.project,
            )
            if authority.project is not None and projects is not None:
                await run_in_threadpool(
                    projects.assert_current,
                    authority.project,
                )
            status = read_status(data)
            if (
                authority.archive
                and history is not None
                and authority.project is not None
            ):
                if status == 403:
                    return {"code": "ASSET_UNAVAILABLE"}
                if status == 422:
                    return {
                        "error": "The requested enterprise result is unavailable.",
                    }
                if status != 200:
                    raise HTTPException(502, "Enterprise result unavailable")
                await run_in_threadpool(
                    history.capture,
                    authority.project,
                    authority.query_id,
                    ReadEvidence(
                        operation=operation,
                        arguments=arguments,
                        digest=result_digest(data),
                    ),
                )
            return data
        except HTTPException as error:
            status = error.status_code
            raise
        except asyncio.CancelledError:
            status = 499
            raise
        except Exception:
            status = 502
            raise
        finally:
            await audit_enterprise_query(
                operations,
                authority.session.user,
                authority.query_id,
                status,
                service=operation.split("/", 1)[0],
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
        if authority.archive and history is not None:
            note = history.context(authority.project, authority.query_id)
        else:
            note = projects.note(authority.project)["text"]
        skill = authority.project.skill
        result = {"note": note}
        if skill is not None:
            result["skill_instructions"] = skill.definition.instructions
        return result

    @router.post("/knowledge")
    async def knowledge(
        body: KnowledgeQuery,
        authority: _AuthorizedRead = Depends(
            partial(require_turn, "knowledge"),
        ),
    ):
        return await read(authority, "knowledge", body)

    @router.post("/jira")
    async def jira(
        body: JiraQuery,
        authority: _AuthorizedRead = Depends(partial(require_turn, "jira")),
    ):
        return await read(authority, "jira", body)

    @router.post("/jira/projects")
    async def jira_projects(
        body: JiraProjectDiscovery,
        authority: _AuthorizedRead = Depends(partial(require_turn, "jira")),
    ):
        return await read(authority, "jira/projects", body)

    @router.post("/jira/search")
    async def jira_search(
        body: JiraSearch,
        authority: _AuthorizedRead = Depends(partial(require_turn, "jira")),
    ):
        return await read(authority, "jira/search", body)

    @router.post("/oa")
    async def oa(
        body: WorkOrderQuery,
        authority: _AuthorizedRead = Depends(partial(require_turn, "oa")),
    ):
        return await read(authority, "oa", body)

    @router.post("/gitlab/project")
    async def gitlab_project(
        body: GitLabProjectQuery,
        authority: _AuthorizedRead = Depends(partial(require_turn, "gitlab")),
    ):
        return await read(authority, "gitlab/project", body)

    @router.post("/gitlab/merge-requests")
    async def gitlab_merge_requests(
        body: GitLabMergeRequestQuery,
        authority: _AuthorizedRead = Depends(partial(require_turn, "gitlab")),
    ):
        return await read(authority, "gitlab/merge-requests", body)

    @router.post("/gitlab/merge-request")
    async def gitlab_merge_detail(
        body: GitLabMergeDetailQuery,
        authority: _AuthorizedRead = Depends(partial(require_turn, "gitlab")),
    ):
        return await read(authority, "gitlab/merge-request", body)

    @router.post("/gitlab/pipelines")
    async def gitlab_pipelines(
        body: GitLabPipelineQuery,
        authority: _AuthorizedRead = Depends(partial(require_turn, "gitlab")),
    ):
        return await read(authority, "gitlab/pipelines", body)

    return router
