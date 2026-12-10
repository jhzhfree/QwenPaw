"""Read-only connection checks and metadata-only enterprise audit events."""

from __future__ import annotations

import asyncio
import logging
from contextlib import aclosing

from fastapi import HTTPException
from starlette.concurrency import run_in_threadpool

from .ad_auth import ActiveDirectory, DirectoryUnavailable
from .auth import HubSession, HubUser
from .database import utc_now
from .enterprise import EnterpriseAccess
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


async def check_enterprise(
    access: EnterpriseAccess | None,
    session: HubSession,
) -> dict:
    services = ("knowledge", "jira", "oa")
    directory, *results = await asyncio.gather(
        _directory_check(),
        *(_service_check(access, session, service) for service in services),
    )
    return {
        "checked_at": utc_now(),
        "auth_source": session.user.auth_source,
        "query_enabled": bool(access and access.settings.chat_tools_enabled),
        "checks": {"directory": directory, **dict(zip(services, results))},
    }


async def audit_enterprise_query(
    operations: HubOperationsStore,
    user: HubUser,
    query_id: str,
    status: int,
    *,
    service: str | None = None,
) -> None:
    """Correlate operations without recording input, output or exceptions."""
    detail: dict = {"status": status}
    if service is not None:
        detail["service"] = service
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
