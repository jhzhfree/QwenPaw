"""Stage templates and typed inputs for the project delivery workbench."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from ..enterprise_chat import QUERY_ID_PATTERN

Role = Literal["leader", "product", "engineering", "qa"]
SpecialistRole = Literal["product", "engineering", "qa"]
WorkKind = Literal["delivery", "quality", "product", "coordination"]
Action = Literal["assign", "start", "block", "complete", "rework", "reopen_approval"]
MessageKind = Literal["discussion", "question", "feedback", "reply"]
UserId = Annotated[str, StringConstraints(pattern=QUERY_ID_PATTERN)]
Title = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
]
Summary = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=4000),
]
Reference = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=600)
]
Commit = Annotated[str, StringConstraints(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")]
Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Alias = Annotated[
    str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")
]
Revision = Annotated[int, Field(strict=True, ge=0, le=2_147_483_647)]
MessageSequence = Annotated[int, Field(strict=True, ge=1, le=2_147_483_647)]


class RoleAssignment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: UserId
    roles: list[Role] = Field(max_length=4)


class RolesUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: Revision
    members: list[RoleAssignment] = Field(max_length=200)

    @model_validator(mode="after")
    def unique_people(self):
        if len({item.user_id for item in self.members}) != len(self.members):
            raise ValueError("One role assignment per project member is required")
        return self


class WorkCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: WorkKind
    title: Title
    brief: Summary
    repository: Alias | None = None
    target: Alias | None = None
    request_id: UserId | None = None

    @model_validator(mode="after")
    def release_scope(self):
        if self.kind == "delivery" and (self.repository is None or self.target is None):
            raise ValueError("Delivery work requires a repository and release target")
        if self.kind != "delivery" and self.target is not None:
            raise ValueError("Only delivery work specifies a release target")
        return self


class StageResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: Summary
    reference: Reference | None = None
    commit: Commit | None = None
    sha256: Digest | None = None
    target: Alias | None = None


class StageChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: Revision
    action: Action
    assignee_id: UserId | None = None
    result: StageResult | None = None
    gitlab_run_id: UserId | None = None

    @model_validator(mode="after")
    def action_input(self):
        if self.assignee_id is not None and self.action != "assign":
            raise ValueError("Only assignment specifies an assignee")
        if (self.result is not None) != (self.action not in ("assign", "start")):
            raise ValueError("This action requires a result or reason")
        if self.gitlab_run_id is not None and (
            self.action != "complete"
            or self.result is None
            or self.result.model_dump(exclude_none=True).keys() != {"summary"}
        ):
            raise ValueError("Completing from a GitLab receipt accepts only a summary")
        return self


class WorkMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: MessageKind
    text: Summary
    reply_to: MessageSequence | None = None
    mentions: list[UserId] = Field(default_factory=list, max_length=20)
    notify_bot: bool = Field(default=False, strict=True)
    request_id: UserId | None = None
    agents: list[SpecialistRole] = Field(default_factory=list, max_length=3)
    delegate: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def reply_reference(self):
        if (self.kind == "reply") != (self.reply_to is not None):
            raise ValueError("A reply must reference a message in this work item")
        if (self.delegate or self.agents) and self.request_id is None:
            raise ValueError("Agent dispatch requires a stable request ID")
        return self


@dataclass(frozen=True)
class Stage:
    key: str
    role: Role
    requires: tuple[str, ...] = ()


@dataclass(frozen=True)
class Workflow:
    starters: frozenset[Role]
    stages: tuple[Stage, ...]


WORKFLOWS: dict[WorkKind, Workflow] = {
    "delivery": Workflow(
        frozenset({"leader", "product", "engineering"}),
        (
            Stage("requirements", "product"),
            Stage("implementation", "engineering", ("requirements",)),
            Stage("unit_tests", "engineering", ("implementation",)),
            Stage("test_environment", "engineering", ("unit_tests",)),
            Stage("test_cases", "qa", ("requirements",)),
            Stage("baseline", "qa", ("test_environment", "test_cases")),
            Stage("test_report", "qa", ("baseline",)),
            Stage("package", "engineering", ("test_report",)),
            Stage("backup", "engineering", ("package",)),
            Stage(
                "release_approval",
                "leader",
                ("test_report", "package", "backup"),
            ),
            Stage("production", "engineering", ("release_approval",)),
        ),
    ),
    "quality": Workflow(
        frozenset({"leader", "qa"}),
        (
            Stage("test_cases", "qa"),
            Stage("baseline", "qa", ("test_cases",)),
            Stage("test_report", "qa", ("baseline",)),
        ),
    ),
    "product": Workflow(
        frozenset({"leader", "product"}),
        (
            Stage("market_research", "product"),
            Stage("product_plan", "product", ("market_research",)),
            Stage("product_discussion", "product", ("product_plan",)),
        ),
    ),
    "coordination": Workflow(
        frozenset({"leader", "product", "engineering", "qa"}),
        (
            Stage("coordinate_product", "product"),
            Stage("coordinate_engineering", "engineering"),
            Stage("coordinate_qa", "qa"),
            Stage(
                "lead_review",
                "leader",
                (
                    "coordinate_product",
                    "coordinate_engineering",
                    "coordinate_qa",
                ),
            ),
        ),
    ),
}

REFERENCE_STAGES = frozenset(
    {
        "unit_tests",
        "test_environment",
        "test_cases",
        "baseline",
        "test_report",
        "package",
        "backup",
        "production",
        "market_research",
    }
)
COMMIT_STAGES = frozenset(
    {
        "implementation",
        "unit_tests",
        "test_environment",
        "baseline",
        "test_report",
        "package",
        "production",
    }
)

GITLAB_EVIDENCE_MODES = {
    "implementation": "change",
    "unit_tests": "verify",
    "test_environment": "verify",
}
