# -*- coding: utf-8 -*-
"""Minimal, employee-owned telemetry for enterprise reads."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Literal, TypeVar
from uuid import uuid4

from fastapi import HTTPException, Response
from starlette.concurrency import run_in_threadpool

from ..enterprise_chat import QUERY_ID_HEADER, QUERY_PHASES

if TYPE_CHECKING:
    from .auth import HubUser
    from .operations import HubOperationsStore
    from .project_skills import SkillChoice

CONSOLE_QUERY_SOURCES = (
    "knowledge_console",
    "jira_console",
    "oa_console",
    "gitlab_console",
)
QuerySource = Literal[
    "assistant",
    "knowledge_console",
    "jira_console",
    "oa_console",
    "gitlab_console",
]
ReadService = Literal["knowledge", "jira", "oa", "gitlab"]
_Result = TypeVar("_Result")
_logger = logging.getLogger(__name__)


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
    project_scoped: bool = False,
    skill: SkillChoice | None = None,
) -> None:
    """Correlate operations without recording input, output or exceptions."""
    detail: dict = {"status": status}
    if service is not None:
        detail["service"] = service
    if phase in QUERY_PHASES:
        detail["phase"] = phase
    if duration_ms is not None:
        detail["duration_ms"] = duration_ms
    if source in CONSOLE_QUERY_SOURCES:
        detail["source"] = source
    if skill is not None:
        detail["project_skill"] = skill.model_dump()
    try:
        await run_in_threadpool(
            operations.record,
            actor_user_id=user.user_id,
            actor_username=user.username,
            action="enterprise.read" if service else "enterprise.query",
            resource_type="enterprise_project_query" if project_scoped else "enterprise_query",
            resource_id=query_id,
            correlation_id=query_id,
            outcome="success" if 200 <= status < 300 else "failure",
            detail=detail,
        )
    except Exception:  # pylint: disable=broad-except
        _logger.warning("Enterprise query audit event could not be persisted")


async def record_console_read(
    operations: HubOperationsStore,
    user: HubUser,
    response: Response,
    service: ReadService,
    operation: Callable[[], Awaitable[_Result]],
) -> _Result:
    """Attach a receipt to a direct connector request without changing its payload."""
    query_id = uuid4().hex
    headers = {QUERY_ID_HEADER: query_id, "Cache-Control": "private, no-store"}
    response.headers.update(headers)
    started = time.monotonic()
    status = read_status = 500
    try:
        result = await operation()
        status = read_status = 200
        if isinstance(result, dict) and result.get("code"):
            if result["code"] in (
                "ASSET_UNAVAILABLE",
                "CAPABILITY_UNAVAILABLE",
                "FORBIDDEN",
            ):
                read_status = 403
            else:
                read_status = 502
        return result
    except HTTPException as error:
        status = read_status = error.status_code
        error.headers = {**(error.headers or {}), **headers}
        raise
    except asyncio.CancelledError:
        status = read_status = 499
        raise
    finally:
        elapsed = round((time.monotonic() - started) * 1000)
        if status != 422:
            await audit_enterprise_query(
                operations,
                user,
                query_id,
                read_status,
                service=service,
                duration_ms=elapsed,
            )
        await audit_enterprise_query(
            operations,
            user,
            query_id,
            status,
            source=f"{service}_console",
            duration_ms=elapsed,
        )
