# -*- coding: utf-8 -*-
"""Read-only connection checks and metadata-only enterprise audit events."""

from __future__ import annotations

import asyncio
import time
from contextlib import aclosing
from datetime import date
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from starlette.concurrency import run_in_threadpool

from ..enterprise_chat import QUERY_ID_HEADER, QUERY_ID_PATTERN

from .ad_auth import ActiveDirectory, DirectoryUnavailable
from .auth import HubSession
from .database import utc_now
from .enterprise import EnterpriseAccess, KnowledgeExcerptQuery
from .gitlab import GITLAB_TOOL_FLAGS, MERGE_REQUEST_TOOL, PROJECT_TOOL
from .operations import HubOperationsStore
from .query_telemetry import QuerySource, ReadService, audit_enterprise_query
from .support_checks import EmployeeCheckStore

_EXPECTED_TOOLS = {
    "jira": ("get_jira_issue", "list_jira_issues"),
    "oa": ("get_oa_work_order", "process_oa_work_order"),
}


class ReceiptBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query_ids: list[
        Annotated[str, StringConstraints(pattern=QUERY_ID_PATTERN)]
    ] = Field(min_length=1, max_length=10)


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
            if service == "gitlab":
                projects = await access.gitlab_projects(session)
                visible = [
                    tool
                    for flag, tool in GITLAB_TOOL_FLAGS.items()
                    if any(row[flag] for row in projects)
                ]
                ready = (
                    PROJECT_TOOL in visible and MERGE_REQUEST_TOOL in visible
                )
                return {
                    "status": "ready"
                    if ready
                    else "partial"
                    if visible
                    else "not_granted",
                    "visible_tools": visible,
                    "project_count": len(projects),
                }
            expected = (
                ("get_oa_work_order",)
                if service == "oa" and access.uses_eac("oa")
                else _EXPECTED_TOOLS[service]
            )
            if service == "jira" and access.uses_eac("jira"):
                expected = (*expected, "search_jira_issues")
            found = set()
            async with aclosing(
                access.listed_tools(session, service),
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
                    else "partial"
                    if found
                    else "not_granted"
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
            }.get(error.status_code, "unavailable"),
        }


async def check_employee_access(
    access: EnterpriseAccess | None,
    session: HubSession,
) -> dict:
    services = ("knowledge", "jira", "oa")
    if access is not None and "gitlab" in access.endpoints:
        services = (*services, "gitlab")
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
    snapshots = EmployeeCheckStore(operations.database_path)

    def private_response(response: Response) -> None:
        response.headers["Cache-Control"] = "private, no-store"

    async def run_check(session: HubSession) -> dict:
        if check_slots.locked():
            raise HTTPException(
                429,
                "Enterprise checks are busy. Try again soon.",
            )
        async with check_slots:
            return await check_employee_access(access, session)

    @router.post("/me/check", dependencies=[Depends(private_response)])
    async def my_check(session: HubSession = Depends(require_session)) -> dict:
        return await run_check(session)

    @router.get(
        "/me/check-snapshots",
        dependencies=[Depends(private_response)],
    )
    def my_check_snapshots(
        session: HubSession = Depends(require_session),
    ) -> dict:
        return snapshots.recent(session.user.user_id)

    @router.post(
        "/me/check-snapshots",
        dependencies=[Depends(private_response)],
    )
    async def capture_check_snapshot(
        session: HubSession = Depends(require_session),
    ) -> dict:
        report = await run_check(session)
        return await run_in_threadpool(
            snapshots.capture,
            session.user.user_id,
            report,
        )

    @router.delete(
        "/me/check-snapshots",
        status_code=204,
        dependencies=[Depends(private_response)],
    )
    def clear_check_snapshots(
        session: HubSession = Depends(require_session),
    ) -> None:
        snapshots.clear(session.user.user_id)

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
        source: QuerySource | None = None,
        since: date | None = None,
        until: date | None = None,
        outcome: Literal["success", "error"] | None = None,
        service: ReadService | None = None,
        read_errors: bool = False,
        session: HubSession = Depends(require_session),
    ) -> dict:
        if since and until and since > until:
            raise HTTPException(
                422,
                "Query history start date must not follow end date",
            )
        page = await run_in_threadpool(
            operations.enterprise_query_history,
            session.user.user_id,
            before=before,
            limit=limit,
            source=source,
            since=since.isoformat() if since else None,
            until=until.isoformat() if until else None,
            outcome=outcome,
            service=service,
            read_errors=read_errors,
        )
        if page is None:
            raise HTTPException(404, "Query history cursor not found")
        return page

    @router.get(
        "/me/queries/{query_id}",
        dependencies=[Depends(private_response)],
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

    @router.get(
        "/me/queries/{query_id}/download",
        dependencies=[Depends(private_response)],
    )
    async def download_query(
        query_id: Annotated[str, Path(pattern=QUERY_ID_PATTERN)],
        response: Response,
        session: HubSession = Depends(require_session),
    ) -> dict:
        receipt = await my_query(query_id, session)
        response.headers[
            "Content-Disposition"
        ] = f'attachment; filename="enterprise-query-{query_id}.json"'
        return receipt

    @router.post(
        "/me/query-receipts/export",
        dependencies=[Depends(private_response)],
    )
    async def export_receipts(
        body: ReceiptBatch,
        response: Response,
        session: HubSession = Depends(require_session),
    ) -> dict:
        receipts = await run_in_threadpool(
            operations.enterprise_receipt_batch,
            session.user.user_id,
            body.query_ids,
        )
        if receipts is None:
            raise HTTPException(404, "Query receipt not found")
        exported = utc_now()
        response.headers[
            "Content-Disposition"
        ] = f'attachment; filename="enterprise-receipts-{exported[:10]}.json"'
        return {
            "format": "qwenpaw.enterprise.receipts.v1",
            "exported_at": exported,
            "items": receipts,
        }

    @router.post(
        "/knowledge/excerpts",
        dependencies=[Depends(private_response)],
    )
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
                    operations,
                    session.user,
                    query_id,
                    read_status,
                    service="knowledge",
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
                operations,
                session.user,
                query_id,
                status,
                source="knowledge_console",
                duration_ms=round((time.monotonic() - started) * 1000),
            )

    @router.post(
        "/knowledge/excerpts/download",
        dependencies=[Depends(private_response)],
    )
    async def download_excerpts(
        body: KnowledgeExcerptQuery,
        response: Response,
        session: HubSession = Depends(require_session),
    ) -> dict:
        report = await knowledge_excerpts(body, response, session)
        query_id = report["query_id"]
        response.headers[
            "Content-Disposition"
        ] = f'attachment; filename="knowledge-excerpts-{query_id}.json"'
        return report

    return router
