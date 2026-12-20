# -*- coding: utf-8 -*-
"""Public Hub contract for the two GitLab read capabilities."""

from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
)

PROJECT_ID_PATTERN = r"^[1-9][0-9]{0,17}$"
PROJECT_PATH_PATTERN = (
    r"^[A-Za-z0-9_][A-Za-z0-9_.-]*(/[A-Za-z0-9_][A-Za-z0-9_.-]*)+$"
)
PROJECT_TOOL = "get_gitlab_project"
MERGE_REQUEST_TOOL = "list_gitlab_merge_requests"
MERGE_DETAIL_TOOL = "get_gitlab_merge_request"
PIPELINE_TOOL = "list_gitlab_pipelines"
TEST_PIPELINE_START = "start_gitlab_test_pipeline"
TEST_PIPELINE_APPROVAL = "get_gitlab_test_pipeline_approval"
TEST_PIPELINE_STATUS = "get_gitlab_test_pipeline"
TEST_PIPELINE_TOOLS = frozenset(
    (TEST_PIPELINE_START, TEST_PIPELINE_APPROVAL, TEST_PIPELINE_STATUS)
)
TEST_CHANGE_SOURCE = "read_gitlab_delivery_source"
TEST_CHANGE_COMMIT = "commit_gitlab_test_change"
TEST_CHANGE_APPROVAL = "get_gitlab_change_approval"
TEST_CHANGE_TOOLS = frozenset(
    (TEST_CHANGE_SOURCE, TEST_CHANGE_COMMIT, TEST_CHANGE_APPROVAL)
)
GitLabDeliveryMode = Literal["change", "verify"]
GITLAB_TOOL_FLAGS = {
    "summary": PROJECT_TOOL,
    "merge_requests": MERGE_REQUEST_TOOL,
    "merge_detail": MERGE_DETAIL_TOOL,
    "pipelines": PIPELINE_TOOL,
}
GitLabProjectId = Annotated[
    str,
    StringConstraints(pattern=PROJECT_ID_PATTERN, max_length=18),
]
GitLabState = Literal["opened", "closed", "merged", "all"]
PipelineStatus = Literal[
    "created",
    "waiting_for_resource",
    "preparing",
    "pending",
    "running",
    "success",
    "failed",
    "canceled",
    "skipped",
    "manual",
    "scheduled",
]


class GitLabProjectQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project: GitLabProjectId


class GitLabMergeRequestQuery(GitLabProjectQuery):
    page: int = Field(default=1, strict=True, ge=1, le=100)
    state: GitLabState = "opened"


class GitLabMergeDetailQuery(GitLabProjectQuery):
    iid: GitLabProjectId


class GitLabPipelineQuery(GitLabProjectQuery):
    page: int = Field(default=1, strict=True, ge=1, le=100)
    status: PipelineStatus | None = None
    ref: str | None = Field(
        default=None,
        max_length=255,
        pattern=r"^[A-Za-z0-9_][A-Za-z0-9_./-]{0,254}$",
    )


class GitLabProjectSummary(BaseModel):
    asset_id: GitLabProjectId
    path: str = Field(max_length=256, pattern=PROJECT_PATH_PATTERN)
    name: str = Field(min_length=1, max_length=256)
    default_branch: str = Field(max_length=255)
    archived: bool = Field(strict=True)


class GitLabMergeRequest(BaseModel):
    iid: GitLabProjectId
    title: str = Field(min_length=1, max_length=256)
    state: Literal["opened", "closed", "merged", "locked"]
    updated_at: AwareDatetime


class GitLabMergeRequestPage(BaseModel):
    asset_id: GitLabProjectId
    page: int = Field(strict=True, ge=1, le=100)
    merge_requests: list[GitLabMergeRequest] = Field(max_length=10)
    has_more: bool = Field(strict=True)


class GitLabMergeDetail(GitLabMergeRequest):
    asset_id: GitLabProjectId
    source_branch: str = Field(min_length=1, max_length=255)
    target_branch: str = Field(min_length=1, max_length=255)
    draft: bool = Field(strict=True)


class GitLabPipeline(BaseModel):
    id: GitLabProjectId
    ref: str = Field(min_length=1, max_length=255)
    status: PipelineStatus
    updated_at: AwareDatetime


class GitLabPipelinePage(BaseModel):
    asset_id: GitLabProjectId
    page: int = Field(strict=True, ge=1, le=100)
    pipelines: list[GitLabPipeline] = Field(max_length=10)
    has_more: bool = Field(strict=True)


def parse_result(model, data: dict, project: str):
    if data.get("code") in (
        "ASSET_UNAVAILABLE",
        "CAPABILITY_UNAVAILABLE",
        "FORBIDDEN",
    ):
        raise HTTPException(403, "GitLab project unavailable")
    if data.get("code"):
        raise HTTPException(502, "GitLab service unavailable")
    try:
        result = model.model_validate(data)
    except ValidationError as error:
        raise HTTPException(502, "Invalid GitLab response") from error
    if result.asset_id != project:
        raise HTTPException(502, "GitLab response does not match the project")
    return result
