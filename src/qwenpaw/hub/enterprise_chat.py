"""Authorize each read against the originating employee and runtime."""

from __future__ import annotations

import json
import time
from functools import partial
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, ConfigDict

from ..enterprise_chat import (
    MAX_TOOL_RESULT_BYTES,
    TOOL_PATH,
    TURN_HEADER,
    TURN_PURPOSE,
    TURN_TTL_SECONDS,
)
from .ad_auth import DirectoryUnavailable
from .auth import HubAuthService, HubDatabaseBusyError, HubSession
from .enterprise import EnterpriseAccess, JiraQuery, KnowledgeQuery, OrderId
from .model_service.catalog import ModelCatalog
from .models import RuntimeRecord


class WorkOrderQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: OrderId


def _services(access: EnterpriseAccess) -> list[str]:
    return (["knowledge"] if access.knowledge else []) + list(access.endpoints)


def issue_enterprise_turn(
    access: EnterpriseAccess,
    auth: HubAuthService,
    session: HubSession,
    record: RuntimeRecord,
) -> str:
    user = session.user
    return auth.sign_token_payload(
        {
            "purpose": TURN_PURPOSE,
            "sub": user.user_id,
            "auth_source": user.auth_source,
            "ver": user.token_version,
            "runtime_id": record.runtime_id,
            "services": _services(access),
            "jti": uuid4().hex,
            "exp": min(
                session.expires_at, int(time.time()) + TURN_TTL_SECONDS
            ),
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
) -> APIRouter:
    router = APIRouter(prefix=TOOL_PATH)

    def require_turn(
        service: Literal["knowledge", "jira", "oa"],
        authorization: str = Header(default=""),
        turn: str = Header(default="", alias=TURN_HEADER),
    ) -> HubSession:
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
        if service not in claims.get(
            "services", []
        ) or service not in _services(access):
            raise HTTPException(403, "Enterprise chat tool is unavailable")
        return session

    @router.post("/knowledge")
    async def knowledge(
        body: KnowledgeQuery,
        session: HubSession = Depends(partial(require_turn, "knowledge")),
    ):
        return _bounded_result(await access.search(session, body))

    @router.post("/jira")
    async def jira(
        body: JiraQuery,
        session: HubSession = Depends(partial(require_turn, "jira")),
    ):
        return _bounded_result(await access.query_jira(session, body))

    @router.post("/oa")
    async def oa(
        body: WorkOrderQuery,
        session: HubSession = Depends(partial(require_turn, "oa")),
    ):
        result = await access.tool(
            session,
            "oa",
            "get_oa_work_order",
            {"asset_id": body.order_id},
        )
        return _bounded_result(result)

    return router
