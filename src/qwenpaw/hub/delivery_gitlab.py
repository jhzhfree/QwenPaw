"""Current GitLab activity for the repository named by a delivery task."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from starlette.concurrency import run_in_threadpool

from .auth import HubSession
from .database import utc_now
from .delivery_store import DeliveryStore
from .enterprise import EnterpriseAccess
from .enterprise_projects import ProjectId
from .gitlab import GitLabMergeRequestQuery, GitLabPipelineQuery, GitLabProjectId
from .query_telemetry import record_console_read


def delivery_gitlab_router(
    store: DeliveryStore, access: EnterpriseAccess, require_session
) -> APIRouter:
    router = APIRouter(prefix="/api/hub/enterprise/projects")

    @router.get("/{project_id}/delivery/work/{work_id}/gitlab/{asset_id}")
    async def activity(
        project_id: ProjectId,
        work_id: ProjectId,
        asset_id: GitLabProjectId,
        response: Response,
        view: Literal["merge_requests", "pipelines"] = "pipelines",
        session: HubSession = Depends(require_session),
    ):
        async def read():
            initial = await run_in_threadpool(
                store.repository_access, project_id, work_id, session.user, asset_id
            )
            repo = await access.gitlab_project(session, asset_id)
            if initial[0] not in (repo.asset_id, repo.path):
                raise HTTPException(403, "Repository does not match this delivery task")

            async def recheck():
                current = await run_in_threadpool(store.auth.refresh_session, session)
                if current is None:
                    raise HTTPException(
                        403, "Delivery access changed. Refresh and try again."
                    )
                grant = await run_in_threadpool(
                    store.repository_access, project_id, work_id, current.user, asset_id
                )
                if grant != initial:
                    raise HTTPException(
                        403, "Delivery access changed. Refresh and try again."
                    )
                return current

            current = await recheck()
            if view == "merge_requests":
                page = await access.gitlab_merge_requests(
                    current, GitLabMergeRequestQuery(project=asset_id, state="all")
                )
            else:
                page = await access.gitlab_pipelines(
                    current, GitLabPipelineQuery(project=asset_id)
                )
            await recheck()
            return {
                "repository": repo.path,
                "observed_at": utc_now(),
                "view": view,
                "activity": page.model_dump(mode="json"),
            }

        return await record_console_read(
            store.projects.operations,
            session.user,
            response,
            "gitlab",
            read,
        )

    return router
