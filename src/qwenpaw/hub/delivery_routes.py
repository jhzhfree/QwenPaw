"""Delivery board and team administration for authenticated project users."""

from __future__ import annotations

from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from pydantic import BaseModel, ConfigDict
from starlette.concurrency import run_in_threadpool

from ..enterprise_chat import QUERY_ID_PATTERN
from .auth import HubUser
from .delivery_execution import TestRunRequest
from .delivery_groups import MAX_FILE_BYTES, DeliveryGroups
from .delivery_workflow import (
    MessageSequence,
    RolesUpdate,
    StageChange,
    WorkCreate,
    WorkMessage,
)
from .enterprise_projects import ProjectId


class GroupRead(BaseModel):
    model_config = ConfigDict(extra="forbid")

    through: MessageSequence


def delivery_router(groups: DeliveryGroups, require_user, require_admin) -> APIRouter:
    store = groups.delivery

    def private(response: Response) -> None:
        response.headers["Cache-Control"] = "private, no-store"

    router = APIRouter(prefix="/api/hub", dependencies=[Depends(private)])
    team = "/admin/enterprise/projects/{project_id}/delivery/team"
    board = "/enterprise/projects/{project_id}/delivery"

    @router.get(team)
    def get_team(project_id: ProjectId, _admin: HubUser = Depends(require_admin)):
        return store.team(project_id)

    @router.put(team)
    def configure_team(
        project_id: ProjectId,
        body: RolesUpdate,
        admin: HubUser = Depends(require_admin),
    ):
        return store.configure_team(project_id, body, admin)

    work_path = board + "/work"

    @router.get(work_path)
    def get_board(
        project_id: ProjectId,
        page: int = Query(default=1, ge=1, le=10_000),
        mine: bool = False,
        user: HubUser = Depends(require_user),
    ):
        return store.board(project_id, user, page, mine)

    @router.post(work_path, status_code=201)
    def create(
        project_id: ProjectId,
        body: WorkCreate,
        user: HubUser = Depends(require_user),
    ):
        return store.create(project_id, body, user)

    @router.get(work_path + "/{work_id}")
    def get_work(
        project_id: ProjectId,
        work_id: ProjectId,
        user: HubUser = Depends(require_user),
    ):
        return store.detail(project_id, work_id, user)

    @router.get(work_path + "/{work_id}/events")
    def activity(
        project_id: ProjectId,
        work_id: ProjectId,
        before: int | None = Query(default=None, ge=1, le=2_147_483_647),
        after: int | None = Query(default=None, ge=0, le=2_147_483_647),
        user: HubUser = Depends(require_user),
    ):
        if before is not None and after is not None:
            raise HTTPException(422, "Use one chat history cursor at a time")
        return store.activity(project_id, work_id, user, before, after)

    @router.post(work_path + "/{work_id}/messages", status_code=204)
    def message(
        project_id: ProjectId,
        work_id: ProjectId,
        body: WorkMessage,
        user: HubUser = Depends(require_user),
    ):
        groups.post(project_id, work_id, body, user)

    group = work_path + "/{work_id}/group"

    @router.get(group + "/subtasks")
    def subtasks(
        project_id: ProjectId, work_id: ProjectId, user: HubUser = Depends(require_user)
    ):
        if groups.subtasks is None:
            raise HTTPException(503, "Delivery specialists are unavailable")
        return groups.subtasks.list(project_id, work_id, user)

    def test_executor():
        if groups.subtasks is None or groups.subtasks.executions is None:
            raise HTTPException(404, "GitLab test delivery is disabled")
        return groups.subtasks.executions

    @router.get(group + "/test-runs")
    def test_runs(project_id: ProjectId, work_id: ProjectId, user: HubUser = Depends(require_user)):
        return test_executor().list(project_id, work_id, user)

    @router.get(group + "/test-runs/{run_id}/receipt")
    def test_run_receipt(
        project_id: ProjectId,
        work_id: ProjectId,
        run_id: ProjectId,
        response: Response,
        user: HubUser = Depends(require_user),
    ):
        response.headers["Cache-Control"] = "private, no-store"
        return test_executor().receipt(project_id, work_id, run_id, user)

    @router.post(group + "/test-runs", status_code=202)
    def start_test_run(
        project_id: ProjectId, work_id: ProjectId, body: TestRunRequest,
        user: HubUser = Depends(require_user),
    ):
        return test_executor().start(project_id, work_id, body, user)

    @router.post(group + "/test-runs/{run_id}/migrate", status_code=202)
    async def migrate_test_run(
        project_id: ProjectId,
        work_id: ProjectId,
        run_id: ProjectId,
        user: HubUser = Depends(require_user),
    ):
        return await test_executor().migrate(project_id, work_id, run_id, user)

    @router.post(group + "/test-runs/{run_id}/reconcile", status_code=202)
    def reconcile_test_run(
        project_id: ProjectId,
        work_id: ProjectId,
        run_id: ProjectId,
        user: HubUser = Depends(require_user),
    ):
        return test_executor().reconcile(project_id, work_id, run_id, user)

    @router.put(group + "/read", status_code=204)
    def mark_read(
        project_id: ProjectId,
        work_id: ProjectId,
        body: GroupRead,
        user: HubUser = Depends(require_user),
    ):
        groups.mark_read(project_id, work_id, body.through, user)

    @router.post(group + "/files", status_code=204)
    async def upload(
        project_id: ProjectId,
        work_id: ProjectId,
        request: Request,
        filename: Annotated[str, Query(min_length=1, max_length=160)],
        request_id: Annotated[str | None, Query(pattern=QUERY_ID_PATTERN)] = None,
        user: HubUser = Depends(require_user),
    ):
        await run_in_threadpool(groups.require_access, project_id, work_id, user)
        content = bytearray()
        async for chunk in request.stream():
            if len(content) + len(chunk) > MAX_FILE_BYTES:
                raise HTTPException(413, "Task group files are limited to 2 MiB")
            content.extend(chunk)
        await run_in_threadpool(
            groups.upload,
            project_id,
            work_id,
            user,
            filename.strip(),
            bytes(content),
            request_id,
        )

    @router.get(group + "/files/{sequence}")
    def download(
        project_id: ProjectId,
        work_id: ProjectId,
        sequence: Annotated[int, Path(ge=1, le=2_147_483_647)],
        user: HubUser = Depends(require_user),
    ):
        name, content = groups.download(project_id, work_id, sequence, user)
        return Response(
            content,
            media_type="application/octet-stream",
            headers={
                "Cache-Control": "private, no-store",
                "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name, safe='')}",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @router.post(work_path + "/{work_id}/stages/{stage_key}")
    def stage(
        project_id: ProjectId,
        work_id: ProjectId,
        stage_key: Annotated[str, Path(pattern=r"^[a-z_]{1,32}$")],
        body: StageChange,
        user: HubUser = Depends(require_user),
    ):
        return store.change(project_id, work_id, stage_key, body, user)

    return router
