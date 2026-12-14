"""Hub APIs for project governance and the employee project workspace."""

from __future__ import annotations

from uuid import uuid4

from fastapi import APIRouter, Depends, Response

from .auth import HubUser
from .enterprise_projects import (
    ProjectId,
    ProjectNoteUpdate,
    ProjectSessionCreate,
    ProjectStore,
    ProjectUpdate,
)


def project_router(
    store: ProjectStore,
    require_user,
    require_admin,
):
    def private(response: Response) -> None:
        response.headers["Cache-Control"] = "private, no-store"

    router = APIRouter(prefix="/api/hub", dependencies=[Depends(private)])

    @router.get("/admin/enterprise/projects")
    def admin_list(_admin: HubUser = Depends(require_admin)):
        return {"items": store.list_for_admin()}

    @router.post("/admin/enterprise/projects", status_code=201)
    def admin_create(
        body: ProjectUpdate, admin: HubUser = Depends(require_admin)
    ):
        return store.put(uuid4().hex, body, admin)

    @router.put("/admin/enterprise/projects/{project_id}")
    def admin_update(
        project_id: ProjectId,
        body: ProjectUpdate,
        admin: HubUser = Depends(require_admin),
    ):
        return store.put(project_id, body, admin)

    @router.get("/enterprise/projects")
    def accessible(user: HubUser = Depends(require_user)):
        return {"items": store.list_for_employee(user.user_id)}

    @router.get("/enterprise/projects/{project_id}/sessions")
    def sessions(project_id: ProjectId, user: HubUser = Depends(require_user)):
        return {"items": store.sessions(user.user_id, project_id)}

    @router.get("/enterprise/projects/{project_id}/skills")
    def skills(project_id: ProjectId, user: HubUser = Depends(require_user)):
        return {"items": store.discover_skills(user.user_id, project_id)}

    @router.post("/enterprise/projects/{project_id}/sessions", status_code=201)
    def create_session(
        project_id: ProjectId,
        body: ProjectSessionCreate,
        user: HubUser = Depends(require_user),
    ):
        return store.create_session(user.user_id, project_id, body)

    @router.delete(
        "/enterprise/projects/{project_id}/sessions/{session_id}",
        status_code=204,
    )
    def delete_session(
        project_id: ProjectId,
        session_id: ProjectId,
        user: HubUser = Depends(require_user),
    ):
        store.delete_session(user.user_id, project_id, session_id)

    @router.get(
        "/enterprise/projects/{project_id}/sessions/{session_id}/receipts"
    )
    def receipts(
        project_id: ProjectId,
        session_id: ProjectId,
        user: HubUser = Depends(require_user),
    ):
        return {"items": store.receipts(user.user_id, project_id, session_id)}

    @router.get("/enterprise/projects/{project_id}/sessions/{session_id}/note")
    def note(
        project_id: ProjectId,
        session_id: ProjectId,
        user: HubUser = Depends(require_user),
    ):
        return store.note(store.turn(user.user_id, project_id, session_id))

    @router.put("/enterprise/projects/{project_id}/sessions/{session_id}/note")
    def put_note(
        project_id: ProjectId,
        session_id: ProjectId,
        body: ProjectNoteUpdate,
        user: HubUser = Depends(require_user),
    ):
        return store.put_note(user.user_id, project_id, session_id, body)

    return router
