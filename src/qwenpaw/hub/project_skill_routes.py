"""Administrators manage project skill drafts, versions and grants."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Response

from .auth import HubUser
from .enterprise_projects import ProjectId
from .project_skills import (
    ProjectSkillStore,
    SkillDraft,
    SkillGrantUpdate,
    SkillId,
    SkillRevision,
)

Version = Annotated[int, Path(ge=1, le=2_147_483_647)]


def project_skill_router(store: ProjectSkillStore, require_admin) -> APIRouter:
    def private(response: Response) -> None:
        response.headers["Cache-Control"] = "private, no-store"

    router = APIRouter(
        prefix="/api/hub/admin/enterprise/project-skills",
        dependencies=[Depends(private)],
    )

    @router.get("")
    def list_skills(_admin: HubUser = Depends(require_admin)):
        return {"items": store.list_catalog()}

    @router.post("", status_code=201)
    def create(body: SkillDraft, admin: HubUser = Depends(require_admin)):
        return store.create(body, admin)

    @router.get("/{skill_id}")
    def detail(skill_id: SkillId, _admin: HubUser = Depends(require_admin)):
        return store.detail(skill_id)

    @router.put("/{skill_id}/draft")
    def save(
        skill_id: SkillId,
        body: SkillDraft,
        admin: HubUser = Depends(require_admin),
    ):
        return store.save(skill_id, body, admin)

    @router.post("/{skill_id}/publish")
    def publish(
        skill_id: SkillId,
        body: SkillRevision,
        admin: HubUser = Depends(require_admin),
    ):
        return store.publish(skill_id, body, admin)

    @router.get("/{skill_id}/versions")
    def versions(
        skill_id: SkillId,
        before: int | None = Query(default=None, ge=1, le=2_147_483_647),
        _admin: HubUser = Depends(require_admin),
    ):
        return store.versions(skill_id, before)

    @router.get("/{skill_id}/versions/{version}")
    def inspect(
        skill_id: SkillId,
        version: Version,
        _admin: HubUser = Depends(require_admin),
    ):
        return store.inspect_version(skill_id, version)

    @router.post("/{skill_id}/versions/{version}/copy-to-draft")
    def copy(
        skill_id: SkillId,
        version: Version,
        body: SkillRevision,
        admin: HubUser = Depends(require_admin),
    ):
        return store.copy_version(skill_id, version, body, admin)

    @router.post("/{skill_id}/versions/{version}/withdraw")
    def withdraw(
        skill_id: SkillId,
        version: Version,
        body: SkillRevision,
        admin: HubUser = Depends(require_admin),
    ):
        return store.withdraw(skill_id, version, body, admin)

    @router.put("/{skill_id}/projects/{project_id}")
    def grant(
        skill_id: SkillId,
        project_id: ProjectId,
        body: SkillGrantUpdate,
        admin: HubUser = Depends(require_admin),
    ):
        return store.grant(skill_id, project_id, body, admin)

    return router
