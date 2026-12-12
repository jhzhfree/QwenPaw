"""Public Hub contract for the two GitLab read capabilities."""

from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, ValidationError

PROJECT_ID_PATTERN = r"^[1-9][0-9]{0,17}$"
PROJECT_PATH_PATTERN = r"^[A-Za-z0-9_][A-Za-z0-9_.-]*(/[A-Za-z0-9_][A-Za-z0-9_.-]*)+$"
PROJECT_TOOL = "get_gitlab_project"
MERGE_REQUEST_TOOL = "list_gitlab_merge_requests"
GitLabProjectId = Annotated[str, StringConstraints(pattern=PROJECT_ID_PATTERN, max_length=18)]
GitLabState = Literal["opened", "closed", "merged", "all"]


class GitLabProjectQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project: GitLabProjectId


class GitLabMergeRequestQuery(GitLabProjectQuery):
    page: int = Field(default=1, strict=True, ge=1, le=100)
    state: GitLabState = "opened"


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


def parse_result(model, data: dict, project: str):
    if data.get("code") in ("ASSET_UNAVAILABLE", "CAPABILITY_UNAVAILABLE", "FORBIDDEN"):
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
