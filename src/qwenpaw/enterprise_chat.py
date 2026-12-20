# -*- coding: utf-8 -*-
"""Private Hub-to-runtime contract for employee chat tools."""

from typing import Annotated, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

TURN_HEADER = "X-QwenPaw-Enterprise-Turn"
QUERY_ID_HEADER = "X-QwenPaw-Enterprise-Query-Id"
QUERY_ID_PATTERN = r"^[0-9a-f]{32}$"
QUERY_PHASES = frozenset(
    {
        "admission",
        "runtime_start",
        "forward",
        "runtime_response",
        "session_recheck",
        "completed",
    },
)
TURN_PURPOSE = "enterprise-query-turn"
TURN_TTL_SECONDS = 300
TOOL_PATH = "/api/hub/enterprise-chat"
QUERY_PATH = "console/enterprise-query"
QUERY_CONTRACT_PATH = f"{QUERY_PATH}/contract"
QUERY_CONTRACT_HEADER = "X-QwenPaw-Enterprise-Query-Contract"
MANAGED_QUERY_CONTRACT = "managed-model-v1"
PROJECT_CONTRACT_HEADER = "X-QwenPaw-Enterprise-Project-Contract"
PROJECT_QUERY_CONTRACT = "project-query-v1"
SKILL_CONTRACT_HEADER = "X-QwenPaw-Enterprise-Skill-Contract"
PROJECT_SKILL_CONTRACT = "project-skills-v1"
MAX_TOOL_RESULT_BYTES = 24_000
MAX_PROJECT_CONTEXT_BYTES = 32_768
MAX_SKILL_INSTRUCTIONS = 3000
MAX_ENTERPRISE_READS = 6
MAX_HISTORY_REQUEST_BYTES = 32_768
MAX_HISTORY_RESPONSE_BYTES = 131_072

ReadOperation = Literal[
    "knowledge",
    "jira",
    "jira/projects",
    "jira/search",
    "oa",
    "gitlab/project",
    "gitlab/merge-requests",
    "gitlab/merge-request",
    "gitlab/pipelines",
]
READ_OPERATIONS = frozenset(get_args(ReadOperation))


class EnterpriseQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_id: str = Field(min_length=1, max_length=128)
    question: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=2048
        ),
    ]


class EnterpriseAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answer: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=8000
        ),
    ]
