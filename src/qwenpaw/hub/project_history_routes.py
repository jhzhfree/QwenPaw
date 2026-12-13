"""Private history access, with current authorization for every source."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Response
from starlette.concurrency import run_in_threadpool

from .auth import HubAuthService, HubSession
from .enterprise import EnterpriseAccess
from .enterprise_chat import require_enterprise_model
from .enterprise_projects import ProjectId
from .enterprise_reads import read_enterprise_data, read_status, result_digest
from .model_service.catalog import ModelCatalog
from .project_history import ProjectHistoryStore


def history_router(
    store: ProjectHistoryStore,
    access: EnterpriseAccess,
    auth: HubAuthService,
    catalog: ModelCatalog,
    require_session,
) -> APIRouter:
    def no_store(response: Response) -> None:
        response.headers["Cache-Control"] = "private, no-store"

    router = APIRouter(
        prefix="/api/hub/enterprise/projects/{project_id}/sessions/{session_id}/history",
        dependencies=[Depends(no_store)],
    )
    reopens = asyncio.Semaphore(4)

    @router.get("")
    def list_history(
        project_id: ProjectId,
        session_id: ProjectId,
        session: HubSession = Depends(require_session),
    ):
        return {
            "items": store.list(session.user.user_id, project_id, session_id)
        }

    @router.delete("/{query_id}", status_code=204)
    def delete_history(
        project_id: ProjectId,
        session_id: ProjectId,
        query_id: ProjectId,
        session: HubSession = Depends(require_session),
    ):
        store.delete(session.user.user_id, project_id, session_id, query_id)

    @router.get("/{query_id}")
    async def read_history(
        project_id: ProjectId,
        session_id: ProjectId,
        query_id: ProjectId,
        session: HubSession = Depends(require_session),
    ):
        turn = await run_in_threadpool(
            store.projects.turn,
            session.user.user_id,
            project_id,
            session_id,
        )
        content = await run_in_threadpool(store.load, turn, query_id)
        await run_in_threadpool(
            require_enterprise_model, access, catalog, session.user.user_id
        )
        if reopens.locked():
            raise HTTPException(429, "Project history verification is busy")
        try:
            async with reopens, asyncio.timeout(15):
                for read in content.reads:
                    await run_in_threadpool(
                        store.projects.assert_current, turn
                    )
                    data = await read_enterprise_data(
                        access,
                        session,
                        read.operation,
                        read.arguments,
                        turn,
                    )
                    status = read_status(data)
                    if status != 200:
                        raise HTTPException(status)
                    if result_digest(data) != read.digest:
                        raise HTTPException(
                            409, "Project history sources have changed"
                        )
        except HTTPException as error:
            if error.status_code in (401, 403, 404):
                raise HTTPException(
                    403, "A project history source is unavailable"
                ) from error
            if error.status_code == 409:
                raise
            raise HTTPException(
                503, "Project history could not be verified"
            ) from error
        except (TimeoutError, ValueError) as error:
            raise HTTPException(
                503, "Project history could not be verified"
            ) from error

        current = await run_in_threadpool(auth.refresh_session, session)
        if current is None:
            raise HTTPException(401, "Employee session is no longer active")
        await run_in_threadpool(
            require_enterprise_model, access, catalog, current.user.user_id
        )
        content = await run_in_threadpool(
            store.load, turn, query_id, reader=current.user
        )
        return {"question": content.question, "answer": content.answer}

    return router
