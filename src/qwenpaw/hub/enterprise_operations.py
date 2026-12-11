"""Read-only connection checks and metadata-only enterprise audit events."""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import aclosing
from datetime import date
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from starlette.concurrency import run_in_threadpool

from ..enterprise_chat import QUERY_ID_HEADER, QUERY_ID_PATTERN, QUERY_PHASES

from .ad_auth import ActiveDirectory, DirectoryUnavailable
from .auth import HubSession, HubUser
from .database import utc_now
from .enterprise import EnterpriseAccess, KnowledgeExcerptQuery
from .operations import HubOperationsStore

_logger = logging.getLogger(__name__)
_EXPECTED_TOOLS = {
    "jira": ("get_jira_issue", "list_jira_issues"),
    "oa": ("get_oa_work_order", "process_oa_work_order"),
}


async def _directory_check() -> dict:
    if not ActiveDirectory.session_checks_enabled():
        return {"status": "not_configured"}
    try:
        await run_in_threadpool(ActiveDirectory.probe_session_reader)
    except DirectoryUnavailable:
        return {"status": "unavailable"}
    return {"status": "ready"}


async def _service_check(
    access: EnterpriseAccess | None,
    session: HubSession,
    service: str,
) -> dict:
    if access is None:
        return {"status": "not_configured"}
    if service == "knowledge":
        if access.knowledge is None:
            return {"status": "not_configured"}
    elif service not in access.endpoints:
        return {"status": "not_configured"}
    try:
        async with asyncio.timeout(10):
            if service == "knowledge":
                count = len(await access.bases(session))
                return {
                    "status": "ready" if count else "not_granted",
                    "base_count": count,
                }
            expected = _EXPECTED_TOOLS[service]
            found = set()
            async with aclosing(
                access.listed_tools(session, service)
            ) as tools:
                async for item in tools:
                    name = item.get("name")
                    if name in expected:
                        found.add(name)
                    if len(found) == len(expected):
                        break
            return {
                "status": (
                    "ready"
                    if len(found) == len(expected)
                    else "partial" if found else "not_granted"
                ),
                "visible_tools": [name for name in expected if name in found],
            }
    except TimeoutError:
        return {"status": "timeout"}
    except HTTPException as error:
        return {
            "status": {
                403: "access_denied",
                429: "rate_limited",
            }.get(error.status_code, "unavailable")
        }


async def check_employee_access(
    access: EnterpriseAccess | None,
    session: HubSession,
) -> dict:
    services = ("knowledge", "jira", "oa")
    results = await asyncio.gather(
        *(_service_check(access, session, service) for service in services),
    )
    return {
        "checked_at": utc_now(),
        "auth_source": session.user.auth_source,
        "query_enabled": bool(access and access.settings.chat_tools_enabled),
        "checks": dict(zip(services, results)),
    }


async def check_enterprise(
    access: EnterpriseAccess | None,
    session: HubSession,
) -> dict:
    directory, report = await asyncio.gather(
        _directory_check(),
        check_employee_access(access, session),
    )
    return {**report, "checks": {"directory": directory, **report["checks"]}}


def employee_enterprise_router(
    access: EnterpriseAccess | None,
    operations: HubOperationsStore,
    require_session,
) -> APIRouter:
    router = APIRouter(prefix="/api/hub/enterprise")
    check_slots = asyncio.Semaphore(4)

    def private_response(response: Response) -> None:
        response.headers["Cache-Control"] = "private, no-store"

    @router.post("/me/check", dependencies=[Depends(private_response)])
    async def my_check(session: HubSession = Depends(require_session)) -> dict:
        if check_slots.locked():
            raise HTTPException(
                429, "Enterprise checks are busy. Try again soon."
            )
        async with check_slots:
            return await check_employee_access(access, session)

    @router.get("/me/queries", dependencies=[Depends(private_response)])
    async def my_queries(
        source: Literal["knowledge_console"] | None = None,
        session: HubSession = Depends(require_session),
    ) -> dict:
        items = await run_in_threadpool(
            operations.recent_enterprise_queries,
            session.user.user_id,
            source,
        )
        return {"items": items}

    @router.get("/me/query-history", dependencies=[Depends(private_response)])
    async def my_query_history(
        before: Annotated[str | None, Query(pattern=QUERY_ID_PATTERN)] = None,
        limit: Annotated[int, Query(ge=1, le=50)] = 20,
        source: Literal["knowledge_console"] | None = None,
        since: date | None = None,
        until: date | None = None,
        outcome: Literal["success", "error"] | None = None,
        session: HubSession = Depends(require_session),
    ) -> dict:
        if since and until and since > until:
            raise HTTPException(422, "Query history start date must not follow end date")
        page = await run_in_threadpool(
            operations.enterprise_query_history, session.user.user_id, before=before, limit=limit,
            source=source, since=since.isoformat() if since else None,
            until=until.isoformat() if until else None, outcome=outcome,
        )
        if page is None:
            raise HTTPException(404, "Query history cursor not found")
        return page

    @router.get(
        "/me/queries/{query_id}", dependencies=[Depends(private_response)]
    )
    async def my_query(
        query_id: Annotated[str, Path(pattern=QUERY_ID_PATTERN)],
        session: HubSession = Depends(require_session),
    ) -> dict:
        receipt = await run_in_threadpool(
            operations.enterprise_query_receipt,
            session.user.user_id,
            query_id,
        )
        if receipt is None:
            raise HTTPException(404, "Query receipt not found")
        return receipt

    @router.get("/me/queries/{query_id}/download", dependencies=[Depends(private_response)])
    async def download_query(
        query_id: Annotated[str, Path(pattern=QUERY_ID_PATTERN)],
        response: Response,
        session: HubSession = Depends(require_session),
    ) -> dict:
        receipt = await my_query(query_id, session)
        response.headers["Content-Disposition"] = f'attachment; filename="enterprise-query-{query_id}.json"'
        return receipt

    @router.post("/knowledge/excerpts", dependencies=[Depends(private_response)])
    async def knowledge_excerpts(
        body: KnowledgeExcerptQuery,
        response: Response,
        session: HubSession = Depends(require_session),
    ) -> dict:
        if access is None or access.knowledge is None:
            raise HTTPException(404, "AKB is not configured")
        query_id = uuid4().hex
        response.headers[QUERY_ID_HEADER] = query_id
        started = time.monotonic()
        status = 500
        try:
            report = await access.search_excerpts(session, body)
            status = 200
            reads = [200] * len(report["results"])
            reads.extend(item["status"] for item in report["failures"])
            for read_status in reads:
                await audit_enterprise_query(
                    operations, session.user, query_id, read_status, service="knowledge",
                )
            return {**report, "query_id": query_id}
        except HTTPException as error:
            status = error.status_code
            error.headers = {
                **(error.headers or {}),
                QUERY_ID_HEADER: query_id,
                "Cache-Control": "private, no-store",
            }
            raise
        finally:
            await audit_enterprise_query(
                operations, session.user, query_id, status, source="knowledge_console",
                duration_ms=round((time.monotonic() - started) * 1000),
            )

    @router.post("/knowledge/excerpts/download", dependencies=[Depends(private_response)])
    async def download_excerpts(
        body: KnowledgeExcerptQuery,
        response: Response,
        session: HubSession = Depends(require_session),
    ) -> dict:
        report = await knowledge_excerpts(body, response, session)
        query_id = report["query_id"]
        response.headers["Content-Disposition"] = f'attachment; filename="knowledge-excerpts-{query_id}.json"'
        return report

    return router


async def audit_enterprise_query(
    operations: HubOperationsStore,
    user: HubUser,
    query_id: str,
    status: int,
    *,
    service: str | None = None,
    phase: str | None = None,
    duration_ms: int | None = None,
    source: str | None = None,
) -> None:
    """Correlate operations without recording input, output or exceptions."""
    detail: dict = {"status": status}
    if service is not None:
        detail["service"] = service
    if phase in QUERY_PHASES:
        detail["phase"] = phase
    if duration_ms is not None:
        detail["duration_ms"] = duration_ms
    if source == "knowledge_console":
        detail["source"] = source
    try:
        await run_in_threadpool(
            operations.record,
            actor_user_id=user.user_id,
            actor_username=user.username,
            action="enterprise.read" if service else "enterprise.query",
            resource_type="enterprise_query",
            resource_id=query_id,
            correlation_id=query_id,
            outcome="success" if 200 <= status < 300 else "failure",
            detail=detail,
        )
    except Exception:  # pylint: disable=broad-except
        _logger.warning("Enterprise query audit event could not be persisted")
