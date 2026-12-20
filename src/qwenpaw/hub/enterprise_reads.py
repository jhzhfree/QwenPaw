"""The read-only operations shared by live queries and history verification."""

from __future__ import annotations

import hashlib
import json

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict

from ..enterprise_chat import MAX_TOOL_RESULT_BYTES, ReadOperation
from .auth import HubSession
from .enterprise import (
    EnterpriseAccess,
    JiraQuery,
    JiraSearch,
    KnowledgeQuery,
    OrderId,
)
from .enterprise_projects import ProjectTurn
from .gitlab import (
    GitLabMergeDetailQuery,
    GitLabMergeRequestQuery,
    GitLabPipelineQuery,
    GitLabProjectQuery,
)


class JiraProjectDiscovery(BaseModel):
    model_config = ConfigDict(extra="forbid")


class WorkOrderQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: OrderId


_INPUTS: dict[ReadOperation, type[BaseModel]] = {
    "knowledge": KnowledgeQuery,
    "jira": JiraQuery,
    "jira/projects": JiraProjectDiscovery,
    "jira/search": JiraSearch,
    "oa": WorkOrderQuery,
    "gitlab/project": GitLabProjectQuery,
    "gitlab/merge-requests": GitLabMergeRequestQuery,
    "gitlab/merge-request": GitLabMergeDetailQuery,
    "gitlab/pipelines": GitLabPipelineQuery,
}


def _require_resource(project: ProjectTurn | None, service: str, item: str):
    if project is not None and not project.grant.resources.allows(
        service, item
    ):
        raise HTTPException(403, "Resource unavailable in this project")


def _canonical(result: dict) -> bytes:
    return json.dumps(
        result,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode()


def result_digest(result: dict) -> str:
    return hashlib.sha256(_canonical(result)).hexdigest()


def read_status(data: dict) -> int:
    if data.get("code") == "ASSET_UNAVAILABLE":
        return 403
    if data.get("error"):
        return 422
    if data.get("code") or not data:
        return 502
    return 200


async def _read(
    access: EnterpriseAccess,
    session: HubSession,
    operation: ReadOperation,
    arguments: dict,
    project: ProjectTurn | None,
):
    query = _INPUTS[operation].model_validate(arguments)
    if isinstance(query, KnowledgeQuery):
        if query.base is not None:
            _require_resource(project, "knowledge", query.base)
        bases = (
            frozenset(project.grant.resources.knowledge) if project else None
        )
        return await access.search(session, query, restricted_bases=bases)
    if isinstance(query, JiraQuery):
        _require_resource(project, "jira", query.project)
        return await access.query_jira(session, query)
    if isinstance(query, JiraProjectDiscovery):
        projects = await access.jira_projects(session)
        return {
            "projects": [
                item["key"]
                for item in projects
                if item.get("search")
                and (
                    project is None
                    or project.grant.resources.allows("jira", item["key"])
                )
            ]
        }
    if isinstance(query, JiraSearch):
        _require_resource(project, "jira", query.project)
        page = await access.search_jira(session, query)
        return page.model_dump(mode="json")
    if isinstance(query, WorkOrderQuery):
        _require_resource(project, "oa", query.order_id)
        return await access.query_oa(session, query.order_id)

    _require_resource(project, "gitlab", query.project)
    if isinstance(query, GitLabMergeDetailQuery):
        value = await access.gitlab_merge_detail(
            session, query.project, query.iid
        )
    elif isinstance(query, GitLabMergeRequestQuery):
        value = await access.gitlab_merge_requests(session, query)
    elif isinstance(query, GitLabPipelineQuery):
        value = await access.gitlab_pipelines(session, query)
    else:
        value = await access.gitlab_project(session, query.project)
    return value.model_dump(mode="json")


async def read_enterprise_data(
    access: EnterpriseAccess,
    session: HubSession,
    operation: ReadOperation,
    arguments: dict,
    project: ProjectTurn | None,
) -> dict:
    if (
        project is not None
        and project.skill is not None
        and operation not in project.skill.operations
    ):
        raise HTTPException(403, "Tool unavailable for this project skill")
    result = await _read(access, session, operation, arguments, project)
    if len(_canonical(result)) > MAX_TOOL_RESULT_BYTES:
        return {
            "error": "The enterprise result is too large. Narrow your query."
        }
    return result
