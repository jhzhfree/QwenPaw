"""Delivery board and team administration for authenticated project users."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Response

from .auth import HubUser
from .delivery_store import DeliveryStore
from .delivery_workflow import (
    RolesUpdate,
    StageChange,
    WorkCreate,
    WorkMessage,
)
from .enterprise_projects import ProjectId


def delivery_router(store: DeliveryStore, require_user, require_admin) -> APIRouter:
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
        user: HubUser = Depends(require_user),
    ):
        return store.activity(project_id, work_id, user, before)

    @router.post(work_path + "/{work_id}/messages", status_code=204)
    def message(
        project_id: ProjectId,
        work_id: ProjectId,
        body: WorkMessage,
        user: HubUser = Depends(require_user),
    ):
        return store.discuss(project_id, work_id, body, user)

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
