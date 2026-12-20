# -*- coding: utf-8 -*-
"""Employee-scoped access to managed knowledge and business services."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import re
import ssl
import time
from collections.abc import AsyncGenerator
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Callable, Literal
from uuid import UUID, uuid4

import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from cryptography.fernet import Fernet
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    TypeAdapter,
    UUID4,
    ValidationError,
    model_validator,
)
from starlette.concurrency import run_in_threadpool

from ..enterprise_chat import QUERY_ID_PATTERN
from .auth import HubAuthService, HubSession, HubUser
from .credentials import TenantCredentialVault
from .eac_oa import (
    EACInvocationId,
    EACOAStatus,
    EACReceiptId,
    EAC_OA_APPROVAL_TOOLS,
    EAC_OA_RECONCILE,
    EAC_OA_STATUS,
    EAC_OA_SUBMIT,
    EAC_OA_TIMELINE,
    EAC_OA_WITHDRAW,
    proof_thumbprint,
    sign_proof,
)
from .employee_preferences import (
    GitLabFavoriteStore,
    JiraBookmarkStore,
    KnowledgePresetStore,
)
from .gateway_archive import LegacyArchives, legacy_archive_router
from .gitlab import (
    GITLAB_TOOL_FLAGS,
    TEST_CHANGE_APPROVAL,
    TEST_CHANGE_SOURCE,
    TEST_CHANGE_TOOLS,
    TEST_PIPELINE_APPROVAL,
    TEST_PIPELINE_STATUS,
    TEST_PIPELINE_TOOLS,
    MERGE_DETAIL_TOOL,
    MERGE_REQUEST_TOOL,
    PIPELINE_TOOL,
    PROJECT_ID_PATTERN,
    GitLabDeliveryMode,
    PROJECT_TOOL,
    GitLabMergeDetail,
    GitLabMergeRequestPage,
    GitLabMergeRequestQuery,
    GitLabPipelinePage,
    GitLabPipelineQuery,
    GitLabProjectId,
    GitLabProjectSummary,
    parse_result,
)
from .oa_follow_up import follow_up_page
from .oa_requests import (
    OA_REQUEST_CIPHER,
    OARequestConflict,
    OARequestDataError,
    OARequestStore,
)
from .operations import HubOperationsStore
from .query_telemetry import record_console_read

_MCP_VERSION = "2026-07-28"
_EAC_MCP_VERSION = "2025-11-25"
_MODERN_MCP_PATH = r"/mcp/[a-z0-9][a-z0-9-]*/[a-z0-9][a-z0-9-]*/modern"
_EAC_READ_TOOLS = {
    "jira": frozenset(
        {"get_jira_issue", "list_jira_issues", "search_jira_issues"}
    ),
    "gitlab": frozenset(GITLAB_TOOL_FLAGS.values()),
    "oa": frozenset({"get_oa_work_order"}),
}
_MCP_WRITE_SUBMIT = "io.enterprisemcp/writeRequests/submit"
_MCP_WRITE_WITHDRAW = "io.enterprisemcp/writeRequests/withdraw"
_MCP_WRITE_RECONCILIATION_REQUEST = (
    "io.enterprisemcp/writeRequests/requestReconciliation"
)
_LIMIT = 1024 * 1024
_BASE = r"^KB_[A-Za-z0-9_-]{1,124}$"
_ID = r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$"
_JIRA_PROJECT = r"^[A-Z][A-Z0-9_]{0,31}$"
_PROJECT_ITEM_ID = r"^[A-Z][A-Z0-9_]{0,31}-[1-9][0-9]{0,17}$"
_JIRA_MAX_OFFSET = 990
_KNOWLEDGE_BASE_LIMIT = 4
_KNOWLEDGE_CHUNK_LIMIT = 5
_KNOWLEDGE_QUEUE_WAIT = 2
_KNOWLEDGE_FAILURES = {
    403: "access_denied",
    429: "rate_limited",
    502: "unavailable",
}
_EXCERPT_LENGTH = 1200
_EVIDENCE_CODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
_OA_STATES = (
    "PENDING",
    "APPROVED",
    "REJECTED",
    "EXECUTING",
    "SUCCEEDED",
    "UNKNOWN",
    "RECONCILED",
    "EXPIRED",
    "STALE",
    "WITHDRAWN",
    "CANCELLED",
    "FAILED",
)
_OA_DEADLINE = TypeAdapter(AwareDatetime)
OrderId = Annotated[str, StringConstraints(pattern=_ID)]
OAGateway = Literal["legacy", "eac"]
LegacyOAReceiptId = Annotated[
    str, StringConstraints(min_length=1, max_length=36)
]
Project = Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Z0-9_]{0,49}$")]
KnowledgeBaseId = Annotated[str, StringConstraints(pattern=_BASE)]
JiraIssueId = Annotated[str, StringConstraints(pattern=_PROJECT_ITEM_ID)]
Comment = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=256),
]


class KnowledgeSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    origin: str
    audience: str = Field(min_length=1, max_length=256)
    api_key_file: Path
    fixed_base: str | None = Field(default=None, pattern=_BASE)
    retrieval_concurrency: int = Field(default=8, strict=True, ge=1, le=16)


class GatewayPair(BaseModel):
    model_config = ConfigDict(extra="forbid")

    legacy: str
    eac: str


class GatewayCutover(BaseModel):
    model_config = ConfigDict(extra="forbid")

    jira: GatewayPair | None = None
    oa: GatewayPair | None = None
    gitlab: GatewayPair | None = None
    eac_gitlab_change: str | None = None
    eac_gitlab_test: str | None = None
    legacy_offline: bool = Field(default=False, strict=True)


class EnterpriseSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    issuer: str
    instance: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
    signing_key_file: Path
    workload_status_secret_file: Path | None = None
    ca_file: Path | None = None
    knowledge: KnowledgeSettings | None = None
    jira_endpoint: str | None = None
    jira_browse_url: str | None = None
    jira_bookmark_import_from: str | None = None
    gitlab_endpoint: str | None = None
    gitlab_read_endpoint: str | None = None
    gitlab_test_endpoint: str | None = None
    gitlab_change_endpoint: str | None = None
    gitlab_browse_url: str | None = None
    gitlab_favorite_import_from: str | None = None
    gateway_cutover: GatewayCutover | None = None
    oa_endpoint: str | None = None
    eac_oa_processing_enabled: bool = Field(default=False, strict=True)
    oa_submit_only_enabled: bool = Field(default=False, strict=True)
    oa_withdrawal_enabled: bool = Field(default=False, strict=True)
    oa_timeline_enabled: bool = Field(default=False, strict=True)
    oa_reconciliation_request_enabled: bool = Field(default=False, strict=True)
    chat_tools_enabled: bool = Field(default=False, strict=True)
    chat_model_id: str | None = Field(default=None, pattern=QUERY_ID_PATTERN)
    project_workspaces_enabled: bool = Field(default=False, strict=True)
    project_history_enabled: bool = Field(default=False, strict=True)
    project_skills_enabled: bool = Field(default=False, strict=True)
    project_delivery_enabled: bool = Field(default=False, strict=True)
    project_delivery_gitlab_execution_enabled: bool = Field(
        default=False,
        strict=True,
    )
    project_delivery_block_reminder_hours: int = Field(
        default=24,
        ge=1,
        le=720,
        strict=True,
    )
    project_history_retention_days: int = Field(
        default=30,
        ge=1,
        le=90,
        strict=True,
    )

    @model_validator(mode="after")
    def project_model_policy(self):
        if self.project_workspaces_enabled and (
            not self.chat_tools_enabled or self.chat_model_id is None
        ):
            raise ValueError(
                "Project workspaces require enterprise queries and an organization model",
            )
        if (
            self.project_history_enabled
            and not self.project_workspaces_enabled
        ):
            raise ValueError("Project history requires project workspaces")
        if self.project_skills_enabled and not self.project_workspaces_enabled:
            raise ValueError("Project skills require project workspaces")
        if (
            self.project_delivery_enabled
            and not self.project_workspaces_enabled
        ):
            raise ValueError("Project delivery requires project workspaces")
        if self.project_delivery_gitlab_execution_enabled and (
            not self.project_delivery_enabled
            or not (
                self.gitlab_endpoint
                or all(
                    (
                        self.gitlab_read_endpoint,
                        self.gitlab_change_endpoint,
                        self.gitlab_test_endpoint,
                    )
                )
            )
        ):
            raise ValueError(
                "Test delivery requires project delivery and a GitLab MCP endpoint",
            )
        if (
            self.gitlab_test_endpoint is not None
            or self.gitlab_change_endpoint is not None
        ) and not self.project_delivery_gitlab_execution_enabled:
            raise ValueError(
                "EAC change or test approvals require GitLab test delivery",
            )
        return self


class KnowledgeQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            min_length=1,
            max_length=2048,
        ),
    ]
    base: KnowledgeBaseId | None = None


class KnowledgeExcerptQuery(KnowledgeQuery):
    bases: list[KnowledgeBaseId] | None = Field(
        default=None,
        min_length=1,
        max_length=_KNOWLEDGE_BASE_LIMIT,
    )
    top_k: int = Field(
        default=_KNOWLEDGE_CHUNK_LIMIT,
        strict=True,
        ge=1,
        le=_KNOWLEDGE_CHUNK_LIMIT,
    )


class KnowledgePresetName(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=80),
    ]


class KnowledgePresetCreate(KnowledgePresetName):
    bases: list[KnowledgeBaseId] = Field(
        default_factory=list,
        max_length=_KNOWLEDGE_BASE_LIMIT,
    )
    top_k: int = Field(
        default=_KNOWLEDGE_CHUNK_LIMIT,
        strict=True,
        ge=1,
        le=_KNOWLEDGE_CHUNK_LIMIT,
    )


class KnowledgePresetScope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bases: list[KnowledgeBaseId] = Field(max_length=_KNOWLEDGE_BASE_LIMIT)
    top_k: int = Field(strict=True, ge=1, le=_KNOWLEDGE_CHUNK_LIMIT)


class KnowledgePresetDefault(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(strict=True)


class KnowledgeExcerpt(BaseModel):
    content: str
    truncated: bool
    title: str | None = None
    source_name: str | None = None
    page_no: int | None = None
    evidence_code: str | None = None


def _excerpt(item: object) -> KnowledgeExcerpt | None:
    if not isinstance(item, dict):
        return None
    content = item.get("content")
    if not isinstance(content, str) or not content.strip():
        return None
    # Older AKB deployments return the raw candidate with nested metadata.
    metadata = item.get("metadata")
    source = metadata if isinstance(metadata, dict) else item
    title = item.get("title")
    name = source.get("source_name")
    page = source.get("page_no")
    evidence = source.get("evidence_code")
    return KnowledgeExcerpt(
        content=content[:_EXCERPT_LENGTH],
        truncated=item.get("truncated") is True
        or len(content) > _EXCERPT_LENGTH,
        title=title[:200]
        if isinstance(title, str) and title.strip()
        else None,
        source_name=name[:200]
        if isinstance(name, str) and name.strip()
        else None,
        page_no=page if type(page) is int and 0 < page < 2**31 else None,
        evidence_code=(
            evidence
            if isinstance(evidence, str) and _EVIDENCE_CODE.fullmatch(evidence)
            else None
        ),
    )


class JiraQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project: Project
    issue: str | None = Field(
        default=None,
        pattern=r"^[A-Z][A-Z0-9_]{0,49}-[1-9][0-9]{0,17}$",
        max_length=51,
    )


class JiraSearch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    project: str = Field(pattern=_JIRA_PROJECT)
    start_at: int = Field(default=0, ge=0, le=_JIRA_MAX_OFFSET)
    updated_within_days: Literal[7, 30, 90] | None = None


class JiraIssueSummary(BaseModel):
    issue_key: str = Field(pattern=_PROJECT_ITEM_ID)
    summary: str = Field(min_length=1, max_length=256)
    status: str = Field(min_length=1, max_length=120)
    issue_type: str = Field(min_length=1, max_length=120)


class JiraSearchPage(BaseModel):
    asset_id: str = Field(pattern=_JIRA_PROJECT)
    start_at: int = Field(ge=0, le=_JIRA_MAX_OFFSET, strict=True)
    issues: list[JiraIssueSummary] = Field(max_length=10)
    has_more: bool = Field(strict=True)


class JiraBookmarkBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    issue_keys: list[JiraIssueId] = Field(min_length=1, max_length=10)


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["COMPLETE", "RETURN"]
    expected_version: Annotated[int, Field(strict=True, ge=1, le=999_999_999)]
    comment: Comment
    request_key: UUID4


class OARequest(Decision):
    order_id: OrderId
    retry_of: UUID4 | None = None


class OATimelineEvent(BaseModel):
    event: Literal[
        "SUBMITTED",
        "APPROVED",
        "REJECTED",
        "EXECUTION_STARTED",
        "RECEIPT_RECORDED",
        "OUTCOME_UNKNOWN",
        "RECONCILIATION_REQUESTED",
        "RECONCILED_APPLIED",
        "RECONCILED_NOT_APPLIED",
        "WITHDRAWN",
    ]
    at: AwareDatetime


class OATimeline(BaseModel):
    events: Annotated[list[OATimelineEvent], Field(max_length=16)]


class OAReconciliationRequestResult(BaseModel):
    id: str
    state: Literal["UNKNOWN", "EXECUTING", "SUCCEEDED", "RECONCILED"]
    reconciliation_requested_at: AwareDatetime
    reconciliation: Literal["APPLIED", "NOT_APPLIED"] | None = None


class OAStatusQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_keys: list[UUID4] = Field(min_length=1, max_length=20)
    include_deadline: bool = False


class OAStatusReceipt(BaseModel):
    request_key: UUID4
    approval_id: UUID | EACInvocationId | None
    order_id: OrderId
    action: Literal["COMPLETE", "RETURN"]
    expected_version: int
    state: str
    observed_at: AwareDatetime
    expires_at: AwareDatetime | None = None
    reconciliation: Literal["APPLIED", "NOT_APPLIED"] | None = None
    receipt_outcome: Literal["APPLIED", "STALE"] | None = None
    receipt_id: EACReceiptId | LegacyOAReceiptId | None = None
    events: list[OATimelineEvent] | None = None
    gateway: OAGateway | None = None
    archived_at: AwareDatetime | None = None
    original_state: str | None = None
    reviewed_at: AwareDatetime | None = None


class LegacyOAReceipt(BaseModel):
    asset_id: OrderId
    status: Literal["PENDING", "COMPLETED", "RETURNED"]
    version: int = Field(strict=True, ge=1, le=1_000_000_000)
    outcome: Literal["APPLIED", "STALE"]
    receipt_id: LegacyOAReceiptId


def _matching_oa_status(status: dict, order_id: str) -> bool:
    return (
        status.get("tool") == "process_oa_work_order"
        and status.get("asset") == order_id
    )


def _oa_write_summary(reply: dict, order_id: str) -> dict | None:
    data = reply.get("structuredContent")
    if (
        reply.get("isError") is True
        or not isinstance(data, dict)
        or not _matching_oa_status(data, order_id)
        or data.get("state") not in _OA_STATES
        or not isinstance(data.get("id"), str)
        or not 1 <= len(data["id"]) <= 64
    ):
        return None
    return {key: data[key] for key in ("id", "tool", "asset", "state")}


def _https(url: str, path: str) -> str:
    target = httpx.URL(url)
    if (
        not target.is_absolute_url
        or target.scheme != "https"
        or not target.host
        or target.userinfo
        or target.query
        or target.fragment
        or not re.fullmatch(path, target.path)
        or target.raw_path.decode("ascii") != target.path
    ):
        raise ValueError("Invalid enterprise HTTPS endpoint")
    return str(target).rstrip("/")


def _file_text(path: Path) -> str:
    if not path.is_absolute():
        raise ValueError("Enterprise secret paths must be absolute")
    return path.read_text(encoding="utf-8").strip()


def _client_id(user: HubUser) -> str:
    return f"qwenpaw-{UUID(hex=user.user_id)}"


def _oa_project(order_id: str) -> str:
    if not re.fullmatch(_PROJECT_ITEM_ID, order_id):
        raise HTTPException(422, "Use a project-qualified OA work order ID")
    return order_id.rsplit("-", 1)[0]


def _terms(text: str) -> set[str]:
    terms = set(re.findall(r"[a-z0-9]+", text.casefold()))
    for word in re.findall(r"[\u3400-\u9fff]+", text):
        terms.update(word[index : index + 2] for index in range(len(word) - 1))
        if len(word) == 1:
            terms.add(word)
    return terms


class EnterpriseAccess:
    def __init__(
        self,
        settings: EnterpriseSettings,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.settings = settings
        self.issuer = _https(
            settings.issuer,
            r"/(?:[A-Za-z0-9._-]+/)*identity",
        )
        key = serialization.load_pem_private_key(
            _file_text(settings.signing_key_file).encode(),
            password=None,
        )
        if not isinstance(key, RSAPrivateKey) or key.key_size < 2048:
            raise ValueError(
                "Enterprise signing requires an RSA key of at least 2048 bits",
            )
        self.key = key
        numbers = key.public_key().public_numbers()
        self.kid = hashlib.sha256(
            self.key.public_key().public_bytes(
                serialization.Encoding.DER,
                serialization.PublicFormat.SubjectPublicKeyInfo,
            ),
        ).hexdigest()

        def unsigned(value: int) -> str:
            raw = value.to_bytes((value.bit_length() + 7) // 8, "big")
            return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

        self.jwk = dict(
            kty="RSA",
            alg="RS256",
            use="sig",
            kid=self.kid,
            n=unsigned(numbers.n),
            e=unsigned(numbers.e),
        )
        self.status_secret = (
            _file_text(settings.workload_status_secret_file)
            if settings.workload_status_secret_file
            else ""
        )
        self.endpoints = {
            kind: _https(
                endpoint,
                rf"(?:{_MODERN_MCP_PATH}|/mcp/qwenpaw/{kind})",
            )
            for kind, endpoint in (
                ("jira", settings.jira_endpoint),
                ("oa", settings.oa_endpoint),
            )
            if endpoint is not None
        }
        self.gitlab_delivery_endpoint = (
            _https(settings.gitlab_endpoint, _MODERN_MCP_PATH)
            if settings.gitlab_endpoint is not None
            else None
        )
        if settings.gitlab_read_endpoint is not None:
            self.endpoints["gitlab"] = _https(
                settings.gitlab_read_endpoint, r"/mcp/qwenpaw/gitlab"
            )
        elif self.gitlab_delivery_endpoint is not None:
            self.endpoints["gitlab"] = self.gitlab_delivery_endpoint
        self.gitlab_test_endpoint = (
            _https(settings.gitlab_test_endpoint, r"/mcp/qwenpaw/gitlab-test")
            if settings.gitlab_test_endpoint is not None
            else None
        )
        self.gitlab_change_endpoint = (
            _https(
                settings.gitlab_change_endpoint, r"/mcp/qwenpaw/gitlab-change"
            )
            if settings.gitlab_change_endpoint is not None
            else None
        )
        self.cutover_pairs: dict[str, tuple[str, str]] = {}
        self.cutover_delivery: dict[str, str] = {}
        self.legacy_offline = (
            settings.gateway_cutover is not None
            and settings.gateway_cutover.legacy_offline
        )
        if settings.gateway_cutover is not None:
            self._configure_cutover(settings.gateway_cutover)
        if self.legacy_offline and (
            not self.cutover_pairs.keys() & {"oa", "gitlab"}
            or any(not self.uses_eac(service) for service in self.endpoints)
            or (
                "oa" in self.cutover_pairs
                and not settings.eac_oa_processing_enabled
            )
            or (
                settings.project_delivery_gitlab_execution_enabled
                and not (
                    self.gitlab_change_endpoint and self.gitlab_test_endpoint
                )
            )
        ):
            raise ValueError(
                "Legacy retirement requires cutover mappings and active EAC routes"
            )
        if (
            self.gitlab_test_endpoint or self.gitlab_change_endpoint
        ) and key.key_size > 4096:
            raise ValueError(
                "EAC GitLab approvals require an RSA key up to 4096 bits"
            )
        if len(settings.instance) > 64 and (
            self.gitlab_test_endpoint is not None
            or self.gitlab_change_endpoint is not None
            or any(self.uses_eac(kind) for kind in self.endpoints)
        ):
            raise ValueError(
                "EAC requires a Hub instance ID of at most 64 characters"
            )
        if settings.eac_oa_processing_enabled and (
            not self.uses_eac("oa") or key.key_size > 4096
        ):
            raise ValueError(
                "EAC OA processing requires its OA endpoint and an RSA key up to 4096 bits"
            )
        self.jira_bookmark_import_from = self._legacy_preference_source(
            settings.jira_bookmark_import_from, "jira"
        )
        self.gitlab_favorite_import_from = self._legacy_preference_source(
            settings.gitlab_favorite_import_from, "gitlab"
        )
        self.jira_browse_url = (
            _https(settings.jira_browse_url, r"(?:/[A-Za-z0-9_-]+)*/?")
            if settings.jira_browse_url is not None
            else None
        )
        self.gitlab_browse_url = (
            _https(settings.gitlab_browse_url, r"(?:/[A-Za-z0-9_-]+)*/?")
            if settings.gitlab_browse_url is not None
            else None
        )
        if self.endpoints and not re.fullmatch(
            r"[A-Za-z0-9_-]{43,128}",
            self.status_secret,
        ):
            raise ValueError("MCP requires a dedicated workload status secret")
        self.knowledge = settings.knowledge
        self._knowledge_slots = asyncio.Semaphore(
            self.knowledge.retrieval_concurrency if self.knowledge else 1,
        )
        self.akb_origin = (
            _https(self.knowledge.origin, r"/") if self.knowledge else None
        )
        self.akb_key = (
            _file_text(self.knowledge.api_key_file) if self.knowledge else ""
        )
        if self.knowledge and not re.fullmatch(
            r"[A-Za-z0-9_-]{1,256}",
            self.akb_key,
        ):
            raise ValueError("Invalid AKB credential")
        if not self.endpoints and self.knowledge is None:
            raise ValueError("Configure an enterprise application")
        self.verify = ssl.create_default_context(cafile=settings.ca_file)
        self.transport = transport

    @classmethod
    def from_environment(
        cls,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> EnterpriseAccess | None:
        file = os.getenv("QWENPAW_HUB_ENTERPRISE_CONFIG_FILE", "").strip()
        if not file:
            return None
        return cls(
            EnterpriseSettings.model_validate_json(_file_text(Path(file))),
            transport,
        )

    def generation(self, user: HubUser) -> str:
        return hashlib.sha256(
            f"{self.issuer}:{user.user_id}:{user.auth_source}:{user.token_version}".encode(),
        ).hexdigest()

    def uses_eac(self, service: str) -> bool:
        suffix = f"/mcp/qwenpaw/{service}"
        return self.endpoints.get(service, "").endswith(suffix)

    def _legacy_preference_source(
        self, endpoint: str | None, service: str
    ) -> str | None:
        if endpoint is None:
            return None
        if not self.uses_eac(service):
            raise ValueError(
                f"{service} preference import requires an EAC endpoint"
            )
        return _https(endpoint, _MODERN_MCP_PATH)

    def gitlab_eac_endpoint(self, mode: GitLabDeliveryMode) -> str | None:
        return (
            self.gitlab_change_endpoint
            if mode == "change"
            else self.gitlab_test_endpoint
        )

    def _configure_cutover(self, cutover: GatewayCutover) -> None:
        for service in ("jira", "oa", "gitlab"):
            pair = getattr(cutover, service)
            if pair is None:
                continue
            endpoints = (
                _https(pair.legacy, _MODERN_MCP_PATH),
                _https(pair.eac, rf"/mcp/qwenpaw/{service}"),
            )
            if self.endpoints.get(service) not in endpoints:
                raise ValueError(
                    f"Active {service} endpoint must match its cutover pair"
                )
            self.cutover_pairs[service] = endpoints
        if cutover.gitlab is None:
            if cutover.eac_gitlab_change or cutover.eac_gitlab_test:
                raise ValueError(
                    "GitLab receipt endpoints require a GitLab cutover pair"
                )
            return
        legacy, reads = self.cutover_pairs["gitlab"]
        if self.gitlab_delivery_endpoint not in (None, legacy):
            raise ValueError(
                "Active legacy GitLab endpoint must match its cutover pair"
            )
        for mode, service, configured in (
            ("change", "gitlab-change", cutover.eac_gitlab_change),
            ("verify", "gitlab-test", cutover.eac_gitlab_test),
        ):
            endpoint = self.gitlab_eac_endpoint(mode)
            retained = _https(
                configured or reads.removesuffix("/gitlab") + f"/{service}",
                rf"/mcp/qwenpaw/{service}",
            )
            if endpoint not in (None, retained):
                raise ValueError(
                    f"Active {service} endpoint must match its cutover endpoint"
                )
            self.cutover_delivery[mode] = retained

    def gitlab_operation_endpoint(
        self, mode: GitLabDeliveryMode
    ) -> str | None:
        return self.gitlab_eac_endpoint(mode) or self.gitlab_delivery_endpoint

    def gitlab_cutover_matches(
        self, mode: GitLabDeliveryMode, endpoint: str | None
    ) -> bool:
        return "gitlab" in self.cutover_pairs and endpoint in (
            self.cutover_pairs["gitlab"][0],
            self.cutover_delivery[mode],
        )

    def archive_endpoint(
        self, service: str, gateway: Literal["legacy", "eac"]
    ) -> str | None:
        pair = self.cutover_pairs.get(service)
        if pair is None:
            return None
        return pair[0] if gateway == "legacy" else pair[1]

    def _token(
        self,
        session: HubSession,
        audience: str,
        *,
        akb: bool = False,
        eac: bool = False,
        confirmation: str | None = None,
        gitlab_scope: tuple[str, str] | None = None,
        gitlab_source: bool = False,
        gitlab_observe: bool = False,
        legacy_pipeline_id: str | None = None,
    ) -> str:
        now = int(time.time())
        expires = min(now + (300 if confirmation else 60), session.expires_at)
        if expires <= now:
            raise HTTPException(status_code=401, detail="Hub session expired")
        if akb:
            identity = dict(
                sub=session.user.user_id,
                agent_id="qwenpaw-hub",
                qwenpaw_instance_id=self.settings.instance,
            )
        else:
            client = _client_id(session.user)
            identity = dict(
                sub=client,
                client_id=client,
                subject_type="workload",
                scope="mcp:access",
                workload_generation=self.generation(session.user),
            )
            if eac:
                identity["qwenpaw_instance_id"] = self.settings.instance
            if confirmation:
                identity["cnf"] = {"jkt": confirmation}
            if gitlab_scope is not None:
                run, project = gitlab_scope
                identity.update(
                    qwenpaw_delivery_run=run, qwenpaw_delivery_project=project
                )
                if gitlab_source:
                    identity["qwenpaw_delivery_source"] = True
                if gitlab_observe:
                    identity["qwenpaw_delivery_observe"] = True
                if legacy_pipeline_id is not None:
                    identity["qwenpaw_legacy_pipeline"] = legacy_pipeline_id
        return jwt.encode(
            dict(
                iss=self.issuer,
                aud=audience,
                iat=now,
                exp=expires,
                jti=uuid4().hex,
                **identity,
            ),
            self.key,
            algorithm="RS256",
            headers={"kid": self.kid, "typ": "JWT" if akb else "at+jwt"},
        )

    async def _json(
        self,
        verb: str,
        url: str,
        headers: dict[str, str],
        payload=None,
    ) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(
                verify=self.verify,
                trust_env=False,
                follow_redirects=False,
                timeout=httpx.Timeout(15, connect=3),
                transport=self.transport,
            ) as client:
                async with client.stream(
                    verb,
                    url,
                    headers=headers,
                    json=payload,
                ) as response:
                    if response.status_code in (401, 403, 404):
                        raise HTTPException(
                            status_code=403,
                            detail="Enterprise access denied",
                        )
                    if response.status_code == 429:
                        raise HTTPException(
                            status_code=429,
                            detail="Enterprise service rate limit",
                        )
                    response.raise_for_status()
                    raw = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(raw) + len(chunk) > _LIMIT:
                            raise ValueError(
                                "Enterprise response exceeded limit",
                            )
                        raw.extend(chunk)
            body = json.loads(raw)
            if isinstance(body, dict):
                return body
        except (httpx.HTTPError, ValueError, UnicodeError) as error:
            raise HTTPException(
                status_code=502,
                detail="Enterprise service unavailable",
            ) from error
        raise HTTPException(
            status_code=502,
            detail="Invalid enterprise response",
        )

    async def _akb(self, session: HubSession, path: str, payload=None):
        if self.knowledge is None:
            raise HTTPException(
                status_code=404,
                detail="AKB is not configured",
            )
        response = await self._json(
            "GET" if payload is None else "POST",
            f"{self.akb_origin}/api/v1/external/employee/{path}",
            {
                "X-API-Key": self.akb_key,
                "X-QwenPaw-Identity": self._token(
                    session,
                    self.knowledge.audience,
                    akb=True,
                ),
            },
            payload,
        )
        if response.get("success") is not True:
            raise HTTPException(status_code=502, detail="Invalid AKB response")
        return response.get("data")

    async def bases(self, session: HubSession):
        entries = await self._akb(session, "bases")
        if not isinstance(entries, list):
            raise HTTPException(status_code=502, detail="Invalid AKB catalog")
        return [
            {
                "id": entry["knowledgeBaseId"],
                "name": str(entry.get("name") or entry["knowledgeBaseId"]),
                "description": str(entry.get("description") or ""),
            }
            for entry in entries
            if isinstance(entry, dict)
            and isinstance(entry.get("knowledgeBaseId"), str)
            and re.fullmatch(_BASE, entry["knowledgeBaseId"])
            and (
                not self.knowledge.fixed_base
                or entry["knowledgeBaseId"] == self.knowledge.fixed_base
            )
        ]

    async def _select_knowledge_bases(
        self,
        session: HubSession,
        question: str,
        requested: list[str] | None,
        *,
        restricted_bases: frozenset[str] | None = None,
    ) -> tuple[list[dict], int]:
        entries = await self.bases(session)
        if restricted_bases is not None:
            entries = [
                entry for entry in entries if entry["id"] in restricted_bases
            ]
        if requested is not None:
            index = {entry["id"]: entry for entry in entries}
            if any(base not in index for base in requested):
                raise HTTPException(403, "Knowledge base unavailable")
            return [index[base] for base in requested], 0
        terms = _terms(question)
        entries.sort(
            key=lambda base: -len(
                terms & _terms(f"{base['name']} {base['description']}"),
            ),
        )
        return entries[:_KNOWLEDGE_BASE_LIMIT], max(
            0,
            len(entries) - _KNOWLEDGE_BASE_LIMIT,
        )

    async def _knowledge_chunks(
        self,
        session: HubSession,
        question: str,
        base: str,
        *,
        excerpt: bool,
        top_k: int,
    ) -> list:
        try:
            await asyncio.wait_for(
                self._knowledge_slots.acquire(),
                _KNOWLEDGE_QUEUE_WAIT,
            )
        except TimeoutError as error:
            raise HTTPException(429, "Knowledge retrieval is busy") from error
        try:
            data = await self._akb(
                session,
                "retrievals?view=excerpt" if excerpt else "retrievals",
                {"knowledgeBaseId": base, "question": question, "topK": top_k},
            )
        finally:
            self._knowledge_slots.release()
        if not isinstance(data, dict) or not isinstance(
            data.get("chunks"),
            list,
        ):
            raise HTTPException(502, "Invalid AKB retrieval")
        return data["chunks"][:top_k]

    async def _retrieve_knowledge(
        self,
        session: HubSession,
        question: str,
        selected: list[dict],
        *,
        excerpt: bool,
        top_k: int = _KNOWLEDGE_CHUNK_LIMIT,
    ) -> dict:
        async def retrieve(entry):
            chunks = await self._knowledge_chunks(
                session,
                question,
                entry["id"],
                excerpt=excerpt,
                top_k=top_k,
            )
            if excerpt:
                chunks = [
                    value.model_dump(exclude_none=True)
                    for chunk in chunks
                    if (value := _excerpt(chunk)) is not None
                ]
            return {"base": entry, "chunks": chunks}

        results = await asyncio.gather(
            *(retrieve(entry) for entry in selected),
            return_exceptions=True,
        )
        completed, failures = [], []
        for entry, result in zip(selected, results):
            if (
                isinstance(result, HTTPException)
                and result.status_code in _KNOWLEDGE_FAILURES
            ):
                failures.append(
                    {
                        "base_id": entry["id"],
                        "status": result.status_code,
                        "reason": _KNOWLEDGE_FAILURES[result.status_code],
                    },
                )
            elif isinstance(result, BaseException):
                raise result
            else:
                completed.append(result)
        if failures and not completed and not excerpt:
            raise results[0]
        response = {
            "results": completed,
            "unavailable": [item["base_id"] for item in failures],
        }
        if excerpt:
            response["failures"] = failures
        return response

    async def search(
        self,
        session: HubSession,
        query: KnowledgeQuery,
        *,
        restricted_bases: frozenset[str] | None = None,
    ):
        selected, _ = await self._select_knowledge_bases(
            session,
            query.question,
            [query.base] if query.base else None,
            restricted_bases=restricted_bases,
        )
        if restricted_bases is not None and not selected:
            raise HTTPException(
                403,
                "No project knowledge bases are accessible",
            )
        return await self._retrieve_knowledge(
            session,
            query.question,
            selected,
            excerpt=False,
        )

    async def plan_excerpts(
        self,
        session: HubSession,
        query: KnowledgeExcerptQuery,
    ) -> dict:
        if query.bases is not None and (
            query.base or len(set(query.bases)) != len(query.bases)
        ):
            raise HTTPException(
                422,
                "Choose unique knowledge bases using one selector",
            )
        requested = [query.base] if query.base else query.bases
        selected, omitted = await self._select_knowledge_bases(
            session,
            query.question,
            requested,
        )
        if self.knowledge and self.knowledge.fixed_base:
            mode = "fixed"
        else:
            mode = "selected" if requested is not None else "automatic"
        return {
            "selected": selected,
            "omitted": omitted,
            "mode": mode,
            "top_k": query.top_k,
        }

    async def search_excerpts(
        self,
        session: HubSession,
        query: KnowledgeExcerptQuery,
    ):
        scope = await self.plan_excerpts(session, query)
        result = await self._retrieve_knowledge(
            session,
            query.question,
            scope["selected"],
            excerpt=True,
            top_k=query.top_k,
        )
        return {**scope, **result}

    async def rpc(
        self,
        session: HubSession,
        service: str,
        method: str,
        name: str | None,
        params: dict,
        *,
        gitlab_delivery: bool = False,
        gitlab_scope: tuple[str, str] | None = None,
        archive_endpoint: str | None = None,
        gitlab_observe: bool = False,
        legacy_pipeline_id: str | None = None,
    ):
        endpoint = (
            self.gitlab_delivery_endpoint
            if gitlab_delivery and service == "gitlab"
            else self.endpoints.get(service)
        )
        gitlab_tools = {
            "gitlab-test": TEST_PIPELINE_TOOLS,
            "gitlab-change": TEST_CHANGE_TOOLS,
        }.get(service)
        if gitlab_tools is not None:
            endpoint = (
                self.gitlab_test_endpoint
                if service == "gitlab-test"
                else self.gitlab_change_endpoint
            )
        if archive_endpoint is not None:
            if not self._archive_rpc_allowed(
                service, method, name, archive_endpoint, gitlab_observe
            ):
                raise HTTPException(
                    403, "Archived gateway operation unavailable"
                )
            endpoint = archive_endpoint
        if endpoint is None:
            raise HTTPException(
                status_code=404,
                detail="Enterprise application is not configured",
            )
        if self.legacy_offline and not endpoint.endswith(
            f"/mcp/qwenpaw/{service}"
        ):
            raise HTTPException(503, "The legacy gateway is offline")
        request_id = uuid4().hex
        eac = endpoint.endswith(f"/mcp/qwenpaw/{service}")
        if gitlab_scope is not None and not (
            gitlab_tools is not None
            and method == "tools/call"
            and name in gitlab_tools
        ):
            raise HTTPException(403, "GitLab test delivery unavailable")
        if (
            gitlab_observe
            and (
                gitlab_scope is None
                or method != "tools/call"
                or name
                not in (
                    TEST_CHANGE_APPROVAL,
                    TEST_PIPELINE_APPROVAL,
                    TEST_PIPELINE_STATUS,
                )
                or (
                    legacy_pipeline_id is not None
                    and (
                        service != "gitlab-test"
                        or name != TEST_PIPELINE_STATUS
                        or not re.fullmatch(
                            PROJECT_ID_PATTERN, legacy_pipeline_id
                        )
                    )
                )
            )
            or legacy_pipeline_id is not None
            and not gitlab_observe
        ):
            raise HTTPException(403, "GitLab receipt lookup unavailable")
        proof = (
            service == "oa"
            and eac
            and (
                self.settings.eac_oa_processing_enabled
                or archive_endpoint is not None
            )
            and method == "tools/call"
            and name in EAC_OA_APPROVAL_TOOLS
        ) or gitlab_scope is not None
        if eac and not (
            method == "tools/list"
            or (
                method == "tools/call"
                and name in _EAC_READ_TOOLS.get(service, ())
            )
            or proof
        ):
            raise HTTPException(403, "Enterprise operation unavailable")
        protocol = _EAC_MCP_VERSION if eac else _MCP_VERSION
        token = self._token(
            session,
            endpoint,
            eac=eac,
            confirmation=proof_thumbprint(self.jwk) if proof else None,
            gitlab_scope=gitlab_scope,
            gitlab_source=(
                service == "gitlab-change" and name == TEST_CHANGE_SOURCE
            ),
            gitlab_observe=gitlab_observe,
            legacy_pipeline_id=legacy_pipeline_id,
        )
        headers = {
            "Authorization": ("DPoP " if proof else "Bearer ") + token,
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": protocol,
        }
        if proof:
            headers["DPoP"] = sign_proof(self.key, self.jwk, endpoint, token)
        if not eac:
            headers["Mcp-Method"] = method
            if name is not None:
                headers["Mcp-Name"] = name
            params = {
                **params,
                "_meta": {
                    **params.get("_meta", {}),
                    "io.modelcontextprotocol/protocolVersion": protocol,
                    "io.modelcontextprotocol/clientCapabilities": {},
                },
            }
        reply = await self._json(
            "POST",
            endpoint,
            headers,
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": method,
                "params": params,
            },
        )
        if reply.get("jsonrpc") != "2.0" or reply.get("id") != request_id:
            raise HTTPException(status_code=502, detail="Invalid MCP response")
        result = reply.get("result")
        if isinstance(result, dict):
            return result
        if isinstance(reply.get("error"), dict):
            raise HTTPException(
                status_code=403,
                detail="Enterprise operation unavailable",
            )
        raise HTTPException(status_code=502, detail="Invalid MCP result")

    def _archive_rpc_allowed(
        self,
        service: str,
        method: str,
        name: str | None,
        endpoint: str,
        observe: bool,
    ) -> bool:
        if service in ("oa", "gitlab") and endpoint == self.archive_endpoint(
            service, "legacy"
        ):
            if method == "resources/read" and name is not None:
                return bool(
                    re.fullmatch(
                        r"emp://write-requests/(status|timeline)\?key=[0-9a-f-]{36}",
                        name,
                    )
                )
            return (
                service == "gitlab"
                and method == "tools/call"
                and name == TEST_PIPELINE_STATUS
            )
        if service == "oa" and endpoint == self.archive_endpoint("oa", "eac"):
            return method == "tools/call" and name in (
                EAC_OA_STATUS,
                EAC_OA_TIMELINE,
            )
        if observe and method == "tools/call":
            if service == "gitlab-change":
                return (
                    endpoint == self.cutover_delivery.get("change")
                    and name == TEST_CHANGE_APPROVAL
                )
            if service == "gitlab-test":
                return endpoint == self.cutover_delivery.get(
                    "verify"
                ) and name in (
                    TEST_PIPELINE_APPROVAL,
                    TEST_PIPELINE_STATUS,
                )
        return False

    async def tool(
        self,
        session: HubSession,
        service: str,
        name: str,
        arguments: dict,
        *,
        gitlab_delivery: bool = False,
        gitlab_scope: tuple[str, str] | None = None,
        archive_endpoint: str | None = None,
        gitlab_observe: bool = False,
        legacy_pipeline_id: str | None = None,
    ):
        reply = await self.rpc(
            session,
            service,
            "tools/call",
            name,
            {"name": name, "arguments": arguments},
            gitlab_delivery=gitlab_delivery,
            gitlab_scope=gitlab_scope,
            archive_endpoint=archive_endpoint,
            gitlab_observe=gitlab_observe,
            legacy_pipeline_id=legacy_pipeline_id,
        )
        data = reply.get("structuredContent")
        if not isinstance(data, dict):
            raise HTTPException(
                status_code=502,
                detail="Invalid MCP tool result",
            )
        if (
            not gitlab_delivery
            and (
                gitlab_scope is not None
                or self.uses_eac(service)
                and archive_endpoint is None
                or archive_endpoint == self.archive_endpoint("oa", "eac")
                and archive_endpoint is not None
            )
            and reply.get("isError") is not False
        ):
            code = data.get("code")
            if code in ("ASSET_UNAVAILABLE", "OA_ACCESS_DENIED"):
                raise HTTPException(403, "Enterprise access denied")
            if code == "OA_APPLICATION_NOT_FOUND":
                raise HTTPException(404, "OA application unavailable")
            if code == "GITLAB_APPROVAL_NOT_FOUND":
                raise HTTPException(404, "GitLab test request unavailable")
            if code == "GITLAB_APPROVAL_CONFLICT":
                raise HTTPException(
                    409, "GitLab test request conflicts with the approval"
                )
            if code == "OA_APPLICATION_CONFLICT":
                raise HTTPException(
                    409, "OA application conflicts with the original request"
                )
            if code == "OA_APPROVAL_STATE_CONFLICT":
                raise HTTPException(409, "OA approval state has changed")
            if code == "OA_WORK_ORDER_VERSION_CHANGED":
                raise HTTPException(
                    409, "Refresh the OA work order before applying"
                )
            if code == "INVALID_ARGUMENT":
                raise HTTPException(422, "Invalid enterprise request")
            raise HTTPException(502, "Enterprise service unavailable")
        return data

    async def listed_tools(
        self,
        session: HubSession,
        service: str,
        *,
        metadata: dict[str, Any] | None = None,
    ) -> AsyncGenerator[dict[str, Any], None]:
        params: dict[str, Any] = {"_meta": metadata} if metadata else {}
        seen: set[str] = set()
        for _ in range(10):
            page = await self.rpc(session, service, "tools/list", None, params)
            tools = page.get("tools")
            if not isinstance(tools, list):
                raise HTTPException(502, "Invalid MCP tool listing")
            for tool in tools:
                if isinstance(tool, dict):
                    yield tool
            cursor = page.get("nextCursor")
            if cursor is None:
                return
            if not isinstance(cursor, str) or cursor in seen:
                break
            seen.add(cursor)
            params["cursor"] = cursor
        raise HTTPException(502, "Incomplete MCP tool discovery")

    async def jira_projects(self, session: HubSession) -> list[dict]:
        found: dict[str, set[str]] = {}
        async for tool in self.listed_tools(
            session,
            "jira",
            metadata={"io.enterprisemcp/includeJiraProjectGrants": True},
        ):
            name = tool.get("name")
            metadata = tool.get("_meta")
            if name not in (
                "get_jira_issue",
                "list_jira_issues",
                "search_jira_issues",
            ) or not isinstance(metadata, dict):
                continue
            grants = metadata.get("io.enterprisemcp/jiraProjectGrants")
            if isinstance(grants, list):
                for grant in grants:
                    if isinstance(grant, str) and re.fullmatch(
                        _JIRA_PROJECT, grant
                    ):
                        found.setdefault(grant, set()).add(name)
        return [
            {
                "key": key,
                "query": "get_jira_issue" in grants,
                "recent": "list_jira_issues" in grants,
                **({"search": True} if "search_jira_issues" in grants else {}),
            }
            for key, grants in sorted(found.items())
        ]

    async def query_jira(self, session: HubSession, query: JiraQuery):
        arguments = {"asset_id": query.project}
        if query.issue:
            if query.issue.rsplit("-", 1)[0] != query.project:
                raise HTTPException(
                    status_code=422,
                    detail="Issue must belong to the selected project",
                )
            arguments["issue_key"] = query.issue
            return await self.tool(
                session,
                "jira",
                "get_jira_issue",
                arguments,
            )
        return await self.tool(session, "jira", "list_jira_issues", arguments)

    async def search_jira(
        self, session: HubSession, query: JiraSearch
    ) -> JiraSearchPage:
        arguments = {
            "asset_id": query.project,
            **query.model_dump(exclude={"project"}, exclude_none=True),
        }
        data = await self.tool(
            session, "jira", "search_jira_issues", arguments
        )
        if data.get("code") in (
            "ASSET_UNAVAILABLE",
            "CAPABILITY_UNAVAILABLE",
            "FORBIDDEN",
        ):
            raise HTTPException(403, "Jira project search unavailable")
        try:
            page = JiraSearchPage.model_validate(data)
        except ValidationError as error:
            raise HTTPException(502, "Invalid Jira search response") from error
        keys = {item.issue_key for item in page.issues}
        if (
            page.asset_id != query.project
            or page.start_at != query.start_at
            or len(keys) != len(page.issues)
            or any(key.rsplit("-", 1)[0] != query.project for key in keys)
            or (
                page.has_more
                and (not keys or page.start_at + len(keys) > _JIRA_MAX_OFFSET)
            )
        ):
            raise HTTPException(502, "Jira results do not match the search")
        return page

    async def query_oa(self, session: HubSession, order_id: str) -> dict:
        if not self.uses_eac("oa"):
            return await self.tool(
                session, "oa", "get_oa_work_order", {"asset_id": order_id}
            )
        project = _oa_project(order_id)
        result = await self.tool(
            session,
            "oa",
            "get_oa_work_order",
            {"asset_id": project, "work_order_id": order_id},
        )
        version = result.get("version")
        summary, status = result.get("summary"), result.get("status")
        if (
            result.get("asset_id") != project
            or result.get("work_order_id") != order_id
            or not isinstance(summary, str)
            or not isinstance(status, str)
            or type(version) is not int
            or not 1 <= version <= 9007199254740991
        ):
            raise HTTPException(502, "Invalid OA work order response")
        return {
            "asset_id": order_id,
            "project": project,
            "title": summary,
            "status": status,
            "version": version,
        }

    async def eac_oa_tool(
        self,
        session: HubSession,
        arguments: dict,
        tool: str,
        *,
        archive_endpoint: str | None = None,
    ) -> dict:
        order = arguments["asset_id"]
        payload = {
            "asset_id": _oa_project(order),
            "work_order_id": order,
            "expected_version": arguments["expected_version"],
            "action": arguments["action"],
            "comment": arguments["comment"],
        }
        previous = arguments.get("previous_invocation_id")
        if previous:
            payload["previous_invocation_id"] = previous
            if tool == EAC_OA_SUBMIT:
                payload["previous_application"] = arguments[
                    "previous_application"
                ]
        return await self.tool(
            session, "oa", tool, payload, archive_endpoint=archive_endpoint
        )

    async def eac_oa_application(
        self,
        session: HubSession,
        arguments: dict,
        tool: str = EAC_OA_STATUS,
        *,
        archive_endpoint: str | None = None,
    ) -> dict:
        result = await self.eac_oa_tool(
            session, arguments, tool, archive_endpoint=archive_endpoint
        )
        try:
            return EACOAStatus.model_validate(result).application(
                arguments["asset_id"]
            )
        except ValueError as error:
            raise HTTPException(
                502, "Invalid EAC approval response"
            ) from error

    async def gitlab_projects(self, session: HubSession) -> list[dict]:
        found: dict[str, set[str]] = {}
        async for tool in self.listed_tools(
            session,
            "gitlab",
            metadata={"io.enterprisemcp/includeGitLabProjectGrants": True},
        ):
            name, meta = tool.get("name"), tool.get("_meta")
            if (
                not isinstance(name, str)
                or name not in GITLAB_TOOL_FLAGS.values()
                or not isinstance(meta, dict)
                or meta.get("io.enterprisemcp/invocationGranted") is not True
            ):
                continue
            projects = meta.get("io.enterprisemcp/gitlabProjectGrants")
            if isinstance(projects, list):
                for project in projects:
                    if isinstance(project, str) and re.fullmatch(
                        PROJECT_ID_PATTERN,
                        project,
                    ):
                        found.setdefault(project, set()).add(name)
        return [
            {
                "project_id": project,
                **{
                    flag: tool in tools
                    for flag, tool in GITLAB_TOOL_FLAGS.items()
                },
            }
            for project, tools in sorted(
                found.items(),
                key=lambda item: int(item[0]),
            )
        ]

    async def gitlab_project(
        self,
        session: HubSession,
        project: str,
        *,
        gitlab_delivery: bool = False,
    ) -> GitLabProjectSummary:
        data = await self.tool(
            session,
            "gitlab",
            PROJECT_TOOL,
            {"asset_id": project},
            gitlab_delivery=gitlab_delivery,
        )
        return parse_result(GitLabProjectSummary, data, project)

    async def gitlab_merge_requests(
        self,
        session: HubSession,
        query: GitLabMergeRequestQuery,
    ) -> GitLabMergeRequestPage:
        data = await self.tool(
            session,
            "gitlab",
            MERGE_REQUEST_TOOL,
            {
                "asset_id": query.project,
                "page": query.page,
                "state": query.state,
            },
        )
        result = parse_result(GitLabMergeRequestPage, data, query.project)
        keys = {item.iid for item in result.merge_requests}
        if (
            result.page != query.page
            or len(keys) != len(result.merge_requests)
            or (result.has_more and (not keys or result.page == 100))
            or (
                query.state != "all"
                and any(
                    item.state != query.state for item in result.merge_requests
                )
            )
        ):
            raise HTTPException(
                502,
                "GitLab results do not match the requested page",
            )
        return result

    async def gitlab_merge_detail(
        self,
        session: HubSession,
        project: str,
        iid: str,
    ) -> GitLabMergeDetail:
        data = await self.tool(
            session,
            "gitlab",
            MERGE_DETAIL_TOOL,
            {"asset_id": project, "iid": iid},
        )
        result = parse_result(GitLabMergeDetail, data, project)
        if result.iid != iid:
            raise HTTPException(
                502,
                "GitLab response does not match the merge request",
            )
        return result

    async def gitlab_pipelines(
        self,
        session: HubSession,
        query: GitLabPipelineQuery,
    ) -> GitLabPipelinePage:
        data = await self.tool(
            session,
            "gitlab",
            PIPELINE_TOOL,
            {
                "asset_id": query.project,
                **query.model_dump(exclude={"project"}, exclude_none=True),
            },
        )
        result = parse_result(GitLabPipelinePage, data, query.project)
        rows = result.pipelines
        if (
            result.page != query.page
            or len({row.id for row in rows}) != len(rows)
            or (result.has_more and (not rows or query.page == 100))
            or any(
                (query.status is not None and row.status != query.status)
                or (query.ref is not None and row.ref != query.ref)
                for row in rows
            )
        ):
            raise HTTPException(
                502,
                "GitLab results do not match the requested pipelines",
            )
        return result


def enterprise_router(
    access: EnterpriseAccess,
    auth: HubAuthService,
    require_session,
    vault: TenantCredentialVault,
    operations: HubOperationsStore,
    *,
    legacy_archives: LegacyArchives | None = None,
    require_admin=None,
    capture_gitlab=None,
    publish_gitlab=None,
    gitlab_run_policy: Callable[
        [
            HubUser,
            str,
            str,
            GitLabDeliveryMode,
            bool,
            str | None,
            bool,
            str | None,
        ],
        bool,
    ]
    | None = None,
) -> APIRouter:
    router = APIRouter()
    presets = (
        KnowledgePresetStore(
            vault.database_path,
            f"{access.issuer}\n{access.settings.instance}\n{access.akb_origin}\n{access.knowledge.audience}",
        )
        if access.knowledge
        else None
    )
    jira_endpoint = access.endpoints.get("jira")
    preference_scope = f"{access.issuer}\n{access.settings.instance}\n"
    bookmarks = (
        JiraBookmarkStore(
            vault.database_path,
            preference_scope + jira_endpoint,
        )
        if jira_endpoint
        else None
    )
    old_bookmarks = (
        JiraBookmarkStore(
            vault.database_path,
            preference_scope + access.jira_bookmark_import_from,
        )
        if access.jira_bookmark_import_from
        else None
    )
    jira_bookmark_slots = asyncio.Semaphore(4)
    gitlab = access.endpoints.get("gitlab")
    favorites = (
        GitLabFavoriteStore(
            vault.database_path,
            preference_scope + gitlab,
        )
        if gitlab
        else None
    )
    old_favorites = (
        GitLabFavoriteStore(
            vault.database_path,
            preference_scope + access.gitlab_favorite_import_from,
        )
        if access.gitlab_favorite_import_from
        else None
    )
    oa_status_slots = asyncio.Semaphore(4)
    oa = access.endpoints.get("oa")
    legacy_oa = oa is not None and not access.uses_eac("oa")
    eac_processing = access.settings.eac_oa_processing_enabled
    oa_read_only = access.uses_eac("oa") and not eac_processing
    oa_submit_only = eac_processing or (
        legacy_oa and access.settings.oa_submit_only_enabled
    )
    oa_withdrawal = (
        legacy_oa or eac_processing
    ) and access.settings.oa_withdrawal_enabled
    oa_reconciliation = (
        legacy_oa or eac_processing
    ) and access.settings.oa_reconciliation_request_enabled
    active_oa_gateway: OAGateway = "legacy" if legacy_oa else "eac"
    archive_oa_gateway: OAGateway = "eac" if legacy_oa else "legacy"
    archive_oa_endpoint = access.archive_endpoint("oa", archive_oa_gateway)
    oa_timeline = (
        legacy_oa or eac_processing or archive_oa_endpoint is not None
    ) and access.settings.oa_timeline_enabled
    history_cipher = (
        Fernet(vault.get_or_create_system_secret(OA_REQUEST_CIPHER))
        if oa is not None
        and (not oa_read_only or archive_oa_endpoint is not None)
        else None
    )

    def oa_store(endpoint: str) -> OARequestStore:
        assert history_cipher is not None
        return OARequestStore(
            vault.database_path,
            history_cipher,
            preference_scope + endpoint,
        )

    history = oa_store(oa) if oa is not None and not oa_read_only else None
    archive_history = (
        oa_store(archive_oa_endpoint) if archive_oa_endpoint else None
    )

    def request_store(gateway: OAGateway | None = None) -> OARequestStore:
        if gateway is not None and gateway != active_oa_gateway:
            if archive_history is None:
                raise HTTPException(404, "Archived OA connection unavailable")
            return archive_history
        if oa_read_only:
            raise HTTPException(
                403, "OA processing is unavailable for this connection"
            )
        if history is None:
            raise HTTPException(status_code=404, detail="OA is not configured")
        return history

    def preset_store() -> KnowledgePresetStore:
        if presets is None:
            raise HTTPException(404, "AKB is not configured")
        return presets

    def bookmark_store() -> JiraBookmarkStore:
        if bookmarks is None:
            raise HTTPException(404, "Jira is not configured")
        return bookmarks

    def favorite_store() -> GitLabFavoriteStore:
        if favorites is None:
            raise HTTPException(404, "GitLab is not configured")
        return favorites

    def private_response(response: Response) -> None:
        response.headers["Cache-Control"] = "private, no-store"

    async def validate_preset_scope(
        session: HubSession,
        bases: list[str],
    ) -> None:
        if len(set(bases)) != len(bases):
            raise HTTPException(
                422,
                "Knowledge presets require unique libraries",
            )
        if bases:
            await access._select_knowledge_bases(session, "", bases)

    @router.get(
        "/api/hub/enterprise/knowledge/presets",
        dependencies=[Depends(private_response)],
    )
    def list_presets(session: HubSession = Depends(require_session)) -> dict:
        return {"items": preset_store().list(session.user.user_id)}

    @router.post(
        "/api/hub/enterprise/knowledge/presets",
        status_code=201,
        dependencies=[Depends(private_response)],
    )
    async def create_preset(
        body: KnowledgePresetCreate,
        session: HubSession = Depends(require_session),
    ) -> dict:
        store = preset_store()
        await validate_preset_scope(session, body.bases)
        return await run_in_threadpool(
            store.create,
            session.user.user_id,
            body.name,
            body.bases,
            body.top_k,
        )

    @router.get(
        "/api/hub/enterprise/knowledge/presets/{key}/scope",
        dependencies=[Depends(private_response)],
    )
    async def inspect_preset_scope(
        key: UUID4,
        session: HubSession = Depends(require_session),
    ) -> dict:
        preset = await run_in_threadpool(
            preset_store().get,
            session.user.user_id,
            str(key),
        )
        catalog = {entry["id"]: entry for entry in await access.bases(session)}
        available = [
            catalog[base] for base in preset["bases"] if base in catalog
        ]
        missing = len(preset["bases"]) - len(available)
        return {
            "mode": "selected" if preset["bases"] else "automatic",
            "available": available,
            "unavailable_count": missing,
            "catalog_count": len(catalog),
        }

    @router.put(
        "/api/hub/enterprise/knowledge/presets/{key}/scope",
        dependencies=[Depends(private_response)],
    )
    async def replace_preset_scope(
        key: UUID4,
        body: KnowledgePresetScope,
        session: HubSession = Depends(require_session),
    ) -> dict:
        store = preset_store()
        owner = session.user.user_id
        await run_in_threadpool(store.get, owner, str(key))
        await validate_preset_scope(session, body.bases)
        return await run_in_threadpool(
            store.replace_scope,
            owner,
            str(key),
            body.bases,
            body.top_k,
        )

    @router.patch(
        "/api/hub/enterprise/knowledge/presets/{key}",
        dependencies=[Depends(private_response)],
    )
    def rename_preset(
        key: UUID4,
        body: KnowledgePresetName,
        session: HubSession = Depends(require_session),
    ) -> dict:
        return preset_store().rename(session.user.user_id, str(key), body.name)

    @router.put(
        "/api/hub/enterprise/knowledge/presets/{key}/default",
        dependencies=[Depends(private_response)],
    )
    def default_preset(
        key: UUID4,
        body: KnowledgePresetDefault,
        session: HubSession = Depends(require_session),
    ) -> dict:
        return preset_store().set_default(
            session.user.user_id,
            str(key),
            body.enabled,
        )

    @router.delete(
        "/api/hub/enterprise/knowledge/presets/{key}",
        status_code=204,
    )
    def remove_preset(
        key: UUID4,
        session: HubSession = Depends(require_session),
    ) -> None:
        preset_store().delete(session.user.user_id, str(key))

    @router.post(
        "/api/hub/enterprise/knowledge/presets/{key}/apply",
        dependencies=[Depends(private_response)],
    )
    async def apply_preset(
        key: UUID4,
        session: HubSession = Depends(require_session),
    ) -> dict:
        preset = await run_in_threadpool(
            preset_store().get,
            session.user.user_id,
            str(key),
        )
        libraries = []
        if preset["bases"]:
            libraries, _ = await access._select_knowledge_bases(
                session,
                "",
                preset["bases"],
            )
        return {**preset, "libraries": libraries}

    async def authorized_jira_issue(
        session: HubSession,
        issue: str,
    ) -> JiraIssueSummary:
        project = issue.rsplit("-", 1)[0]
        data = await access.query_jira(
            session,
            JiraQuery(project=project, issue=issue),
        )
        if (
            data.get("code")
            or data.get("asset_id") != project
            or data.get("issue_key") != issue
        ):
            raise HTTPException(403, "Jira issue unavailable")
        try:
            return JiraIssueSummary.model_validate(data)
        except ValidationError as error:
            raise HTTPException(502, "Invalid Jira issue response") from error

    async def bookmark_access(
        session: HubSession, keys: list[str]
    ) -> dict[str, str]:
        states = dict.fromkeys(keys, "unconfirmed")

        async def check(key: str) -> None:
            try:
                async with jira_bookmark_slots:
                    await authorized_jira_issue(session, key)
            except HTTPException as error:
                if error.status_code in (401, 403, 404):
                    states[key] = "unavailable"
            else:
                states[key] = "readable"

        try:
            async with asyncio.timeout(12):
                await asyncio.gather(*(check(key) for key in keys))
        except TimeoutError:
            pass
        return states

    @router.post(
        "/api/hub/enterprise/jira/bookmarks/import",
        dependencies=[Depends(private_response)],
    )
    async def import_jira_bookmarks(
        session: HubSession = Depends(require_session),
    ) -> dict:
        if old_bookmarks is None:
            raise HTTPException(404, "Jira bookmark import is not configured")
        owner = session.user.user_id
        rows = await run_in_threadpool(old_bookmarks.list, owner)
        states = await bookmark_access(
            session, [row["issue_key"] for row in rows]
        )
        valid = [row for row in rows if states[row["issue_key"]] == "readable"]
        added = await run_in_threadpool(bookmark_store().copy, owner, valid)
        return {
            "added": added,
            "unconfirmed": list(states.values()).count("unconfirmed"),
        }

    @router.get(
        "/api/hub/enterprise/jira/bookmarks",
        dependencies=[Depends(private_response)],
    )
    async def list_bookmarks(
        project: Annotated[str | None, Query(pattern=_JIRA_PROJECT)] = None,
        session: HubSession = Depends(require_session),
    ) -> dict:
        saved = await run_in_threadpool(
            bookmark_store().list,
            session.user.user_id,
        )
        items = [
            row
            for row in saved
            if project is None or row["issue_key"].rsplit("-", 1)[0] == project
        ]
        grants = None
        if items:
            try:
                grants = {
                    item["key"]
                    for item in await projects(session)
                    if item["query"]
                }
            except HTTPException as error:
                if error.status_code not in (403, 429, 502):
                    raise
        for row in items:
            row["query_granted"] = (
                None
                if grants is None
                else row["issue_key"].rsplit("-", 1)[0] in grants
            )
        return {"items": items}

    @router.post(
        "/api/hub/enterprise/jira/bookmarks/check",
        dependencies=[Depends(private_response)],
    )
    async def check_bookmarks(
        body: JiraBookmarkBatch,
        session: HubSession = Depends(require_session),
    ) -> dict:
        keys = list(dict.fromkeys(body.issue_keys))
        owned = await run_in_threadpool(
            bookmark_store().existing,
            session.user.user_id,
            keys,
        )
        states = await bookmark_access(
            session, [key for key in keys if key in owned]
        )
        return {
            "items": [
                {"issue_key": key, "state": states.get(key, "unavailable")}
                for key in keys
            ],
        }

    @router.post("/api/hub/enterprise/jira/bookmarks/remove", status_code=204)
    def remove_bookmarks(
        body: JiraBookmarkBatch,
        session: HubSession = Depends(require_session),
    ) -> None:
        bookmark_store().delete_many(
            session.user.user_id,
            list(dict.fromkeys(body.issue_keys)),
        )

    @router.put("/api/hub/enterprise/jira/bookmarks/{issue}", status_code=204)
    async def save_bookmark(
        issue: JiraIssueId,
        session: HubSession = Depends(require_session),
    ) -> None:
        store = bookmark_store()
        await authorized_jira_issue(session, issue)
        await run_in_threadpool(store.save, session.user.user_id, issue)

    @router.post(
        "/api/hub/enterprise/jira/bookmarks/{issue}/open",
        dependencies=[Depends(private_response)],
    )
    async def open_bookmark(
        issue: JiraIssueId,
        session: HubSession = Depends(require_session),
    ) -> JiraIssueSummary:
        if not await run_in_threadpool(
            bookmark_store().exists,
            session.user.user_id,
            issue,
        ):
            raise HTTPException(404, "Jira bookmark unavailable")
        return await authorized_jira_issue(session, issue)

    @router.delete(
        "/api/hub/enterprise/jira/bookmarks/{issue}",
        status_code=204,
    )
    def remove_bookmark(
        issue: JiraIssueId,
        session: HubSession = Depends(require_session),
    ) -> None:
        bookmark_store().delete(session.user.user_id, issue)

    def oa_history_endpoint(gateway: OAGateway | None) -> str | None:
        if gateway is None or gateway == active_oa_gateway:
            return None
        request_store(gateway)
        return archive_oa_endpoint

    def require_current_oa(gateway: OAGateway | None) -> None:
        if gateway is not None and gateway != active_oa_gateway:
            raise HTTPException(403, "Archived OA approvals are read-only")

    async def oa_resource(
        uri: str, session: HubSession, endpoint: str | None = None
    ) -> dict:
        result = await access.rpc(
            session,
            "oa",
            "resources/read",
            uri,
            {"uri": uri},
            archive_endpoint=endpoint,
        )
        try:
            data = json.loads(result["contents"][0]["text"])
            if isinstance(data, dict):
                return data
        except (KeyError, IndexError, TypeError, ValueError) as error:
            raise HTTPException(
                status_code=502,
                detail="Invalid OA resource response",
            ) from error
        raise HTTPException(
            status_code=502,
            detail="Invalid OA resource response",
        )

    async def sealed_oa(
        key: str,
        session: HubSession,
        gateway: OAGateway | None = None,
    ) -> dict | None:
        if (
            legacy_archives is None
            or (gateway or active_oa_gateway) != "legacy"
        ):
            return None
        return await run_in_threadpool(
            legacy_archives.get,
            "oa",
            session.user.user_id,
            key,
        )

    async def reject_sealed_oa(
        key: str,
        session: HubSession,
        asset: str | None = None,
        version: int | None = None,
    ) -> None:
        if legacy_oa and await run_in_threadpool(
            request_store().sealed,
            session.user.user_id,
            key,
            asset,
            version,
        ):
            raise HTTPException(
                409, "The original OA application is sealed in the archive"
            )

    async def capture_legacy(service, row) -> tuple[dict, bool]:
        if service == "gitlab":
            if capture_gitlab is None:
                raise HTTPException(
                    409, "Enable GitLab test delivery to collect its archive"
                )
            return await capture_gitlab(row)
        original = {
            "tool": "process_oa_work_order",
            "asset": row["asset"],
            "state": "UNKNOWN",
        }
        user = await run_in_threadpool(
            auth.current_workload_user, row["owner_user_id"]
        )
        if user is None:
            return {"approval": original}, True
        endpoint = access.archive_endpoint("oa", "legacy")
        session = HubSession(user, int(time.time()) + 60)
        key = row["request_key"]
        try:
            status = await oa_resource(
                f"emp://write-requests/status?key={key}",
                session,
                endpoint,
            )
            if (
                not _matching_oa_status(status, row["asset"])
                or status["state"] not in _OA_STATES
            ):
                raise ValueError(
                    "Original OA approval does not match the request"
                )
            original.update(id=str(UUID(status["id"])), state=status["state"])
            if status.get("expires_at"):
                original["expires_at"] = _OA_DEADLINE.validate_python(
                    status["expires_at"]
                ).isoformat()
            if status["state"] == "RECONCILED" and status.get(
                "reconciliation"
            ) in ("APPLIED", "NOT_APPLIED"):
                original["reconciliation"] = status["reconciliation"]
        except (
            HTTPException,
            ValidationError,
            KeyError,
            TypeError,
            ValueError,
        ):
            return {"approval": {**original, "state": "UNKNOWN"}}, True

        if original["state"] == "SUCCEEDED":
            try:
                receipt = LegacyOAReceipt.model_validate(status.get("receipt"))
                arguments = await stored_oa_arguments(key, session, "legacy")
                expected_status = (
                    "COMPLETED"
                    if arguments["action"] == "COMPLETE"
                    else "RETURNED"
                )
                if receipt.asset_id == row["asset"] and (
                    receipt.outcome == "STALE"
                    or (
                        receipt.status == expected_status
                        and receipt.version > arguments["expected_version"]
                    )
                ):
                    original["receipt"] = receipt.model_dump()
            except (HTTPException, ValidationError):
                pass
        data = {"approval": original}
        if access.settings.oa_timeline_enabled:
            try:
                timeline = await oa_resource(
                    f"emp://write-requests/timeline?key={key}",
                    session,
                    endpoint,
                )
                if (
                    _matching_oa_status(timeline, row["asset"])
                    and str(UUID(timeline["id"])) == original["id"]
                ):
                    data["events"] = OATimeline.model_validate(
                        timeline
                    ).model_dump(mode="json")["events"]
            except (
                HTTPException,
                ValidationError,
                KeyError,
                TypeError,
                ValueError,
            ):
                pass
        settled = (
            original["state"]
            in ("REJECTED", "EXPIRED", "WITHDRAWN", "CANCELLED")
            or (
                original["state"] == "RECONCILED"
                and original.get("reconciliation") == "NOT_APPLIED"
            )
            or "receipt" in original
        )
        return data, not settled

    async def oa_status(
        request_key: str, session: HubSession, gateway: OAGateway | None = None
    ) -> dict:
        archived = await sealed_oa(request_key, session, gateway)
        if archived is not None:
            approval = archived["approval"]
            result = {
                **approval,
                "archived_at": archived["captured_at"],
                "original_state": approval["state"],
            }
            if archived["outcome"] is not None:
                result.update(
                    state="RECONCILED",
                    reconciliation=archived["outcome"],
                    reviewed_at=archived["reviewed_at"],
                )
            elif archived["needs_review"]:
                result.update(state="UNKNOWN", reconciliation=None)
            return result
        endpoint = oa_history_endpoint(gateway)
        uses_eac = eac_processing if endpoint is None else gateway == "eac"
        if uses_eac:
            return await access.eac_oa_application(
                session,
                await stored_oa_arguments(request_key, session, gateway),
                archive_endpoint=endpoint,
            )
        original = (
            await stored_oa_arguments(request_key, session, gateway)
            if archive_history is not None
            else None
        )
        status = await oa_resource(
            f"emp://write-requests/status?key={request_key}",
            session,
            endpoint,
        )
        if original and not _matching_oa_status(status, original["asset_id"]):
            raise HTTPException(
                502, "OA status does not match the original application"
            )
        return status

    async def read_oa_timeline(
        key: str,
        order_id: str,
        session: HubSession,
        gateway: OAGateway | None = None,
    ) -> OATimeline:
        if not access.settings.oa_timeline_enabled:
            raise HTTPException(404, "OA request timeline is not enabled")
        archived = await sealed_oa(key, session, gateway)
        if archived is not None:
            if "events" not in archived:
                raise HTTPException(
                    404,
                    "The original OA timeline was unavailable at collection",
                )
            return OATimeline.model_validate({"events": archived["events"]})
        endpoint = oa_history_endpoint(gateway)
        uses_eac = eac_processing if endpoint is None else gateway == "eac"
        if uses_eac:
            data = await access.eac_oa_tool(
                session,
                await stored_oa_arguments(key, session, gateway),
                EAC_OA_TIMELINE,
                archive_endpoint=endpoint,
            )
            matches = data.get("work_order_id") == order_id
        else:
            data = await oa_resource(
                f"emp://write-requests/timeline?key={key}",
                session,
                endpoint,
            )
            matches = _matching_oa_status(data, order_id)
        if not matches:
            raise HTTPException(
                502,
                "OA timeline does not match the original request",
            )
        try:
            return OATimeline.model_validate(data)
        except ValidationError as error:
            raise HTTPException(502, "Invalid OA timeline response") from error

    async def stored_oa_arguments(
        key: str, session: HubSession, gateway: OAGateway | None = None
    ) -> dict:
        try:
            arguments = await run_in_threadpool(
                request_store(gateway).get,
                session.user.user_id,
                key,
            )
        except OARequestDataError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        if arguments is None:
            raise HTTPException(
                status_code=404,
                detail="OA request unavailable",
            )
        return arguments

    async def persist_oa_arguments(
        session: HubSession, arguments: dict, retry_of: str | None = None
    ) -> bool:
        owner = session.user.user_id
        cleared: set[int] = set()
        try:
            if archive_history is not None:
                for row in await run_in_threadpool(
                    archive_history.conflicts, owner, arguments
                ):
                    if row["request_key"] == arguments["request_key"]:
                        raise OARequestConflict(
                            "OA request key belongs to the original gateway"
                        )
                    try:
                        original = await oa_status(
                            row["request_key"], session, archive_oa_gateway
                        )
                    except HTTPException as error:
                        raise OARequestConflict(
                            "The original OA application outcome could not be verified"
                        ) from error
                    state = original.get("state")
                    if state in (
                        "EXPIRED",
                        "WITHDRAWN",
                        "REJECTED",
                        "CANCELLED",
                    ) or (
                        state == "RECONCILED"
                        and original.get("reconciliation") == "NOT_APPLIED"
                        and original.get("reviewed_at") is None
                    ):
                        cleared.add(row["sequence"])
            return await run_in_threadpool(
                request_store().save,
                owner,
                arguments,
                retry_of,
                archive=archive_history,
                cleared_archive=frozenset(cleared),
            )
        except OARequestConflict as error:
            raise HTTPException(409, str(error)) from error
        except OARequestDataError as error:
            raise HTTPException(503, str(error)) from error

    async def check_stored_oa_write(
        arguments: dict, session: HubSession
    ) -> None:
        if archive_history is None:
            return
        stored = await run_in_threadpool(
            request_store().summary,
            session.user.user_id,
            arguments["request_key"],
        )
        if stored is None:
            raise HTTPException(404, "OA request unavailable")
        await persist_oa_arguments(session, arguments, stored.get("retry_of"))

    async def submit_oa_approval(arguments: dict, session: HubSession) -> dict:
        if eac_processing:
            result = await access.eac_oa_application(
                session, arguments, EAC_OA_SUBMIT
            )
            if result["state"] == "PENDING":
                result["code"] = "WRITE_APPROVAL_REQUIRED"
            return result
        reply = await access.rpc(
            session,
            "oa",
            _MCP_WRITE_SUBMIT,
            None,
            {"name": "process_oa_work_order", "arguments": arguments},
        )
        data = reply.get("structuredContent")
        if isinstance(data, dict) and reply.get("isError") is True:
            code = data.get("code")
            if code in ("CAPABILITY_UNAVAILABLE", "FORBIDDEN", "NOT_FOUND"):
                raise HTTPException(403, "OA approval submission denied")
            if code in ("WRITE_KEY_CONFLICT", "WRITE_REQUEST_STALE"):
                raise HTTPException(
                    409,
                    "Original OA request cannot be submitted",
                )
            if code == "WRITE_QUEUE_LIMIT":
                raise HTTPException(429, "OA approval queue is full")
        result = _oa_write_summary(reply, arguments["asset_id"])
        if result is not None:
            if result["state"] == "PENDING":
                result.update(
                    code="WRITE_APPROVAL_REQUIRED",
                    write_request_id=result["id"],
                )
            return result
        raise HTTPException(
            502,
            "OA approval submission could not be confirmed",
        )

    @router.get("/api/hub/enterprise")
    def settings(session: HubSession = Depends(require_session)):
        return {
            "knowledge": access.knowledge is not None,
            "jira": "jira" in access.endpoints,
            **(
                {"jira_bookmark_import_enabled": True} if old_bookmarks else {}
            ),
            **(
                {"jira_browse_url": access.jira_browse_url}
                if "jira" in access.endpoints and access.jira_browse_url
                else {}
            ),
            **(
                {"gitlab": True, "gitlab_browse_url": access.gitlab_browse_url}
                if "gitlab" in access.endpoints
                else {}
            ),
            **(
                {"gitlab_favorite_import_enabled": True}
                if old_favorites
                else {}
            ),
            "oa": "oa" in access.endpoints,
            **(
                {"legacy_archive_services": list(legacy_archives.scopes)}
                if legacy_archives
                else {}
            ),
            **(
                {"legacy_gateway_offline": True}
                if access.legacy_offline
                else {}
            ),
            **(
                {"oa_history_gateway": archive_oa_gateway}
                if archive_history is not None
                else {}
            ),
            **({"oa_read_only": True} if oa_read_only else {}),
            **({"eac_oa_processing_enabled": True} if eac_processing else {}),
            "oa_submit_only_enabled": oa_submit_only,
            "oa_withdrawal_enabled": oa_withdrawal,
            "oa_timeline_enabled": oa_timeline,
            "oa_reconciliation_request_enabled": oa_reconciliation,
            "chat_tools_enabled": access.settings.chat_tools_enabled,
            "chat_model_managed": access.settings.chat_model_id is not None,
            "project_workspaces_enabled": access.settings.project_workspaces_enabled,
            "project_history_enabled": access.settings.project_history_enabled,
            "project_skills_enabled": access.settings.project_skills_enabled,
            "project_delivery_enabled": access.settings.project_delivery_enabled,
            "project_delivery_gitlab_execution_enabled": access.settings.project_delivery_gitlab_execution_enabled,
            "project_history_retention_days": access.settings.project_history_retention_days,
            "client_id": _client_id(session.user),
            "issuer": access.issuer,
        }

    @router.get("/identity/.well-known/jwks.json", include_in_schema=False)
    def jwks():
        return {"keys": [access.jwk]}

    @router.get(
        "/identity/v1/workloads/{client_id}/{operation}",
        include_in_schema=False,
    )
    async def policy(
        client_id: str,
        operation: Literal["policy", "revocation-state"],
        authorization: str = Header(default=""),
        delivery_run: str | None = None,
        gitlab_project: str | None = None,
        gitlab_change: bool = False,
        gitlab_source: bool = False,
        gitlab_endpoint: str | None = None,
        gitlab_observe: bool = False,
        gitlab_legacy_pipeline: str | None = None,
        oa_execution_endpoint: str | None = None,
    ):
        if not access.status_secret or not hmac.compare_digest(
            authorization.encode(),
            f"Bearer {access.status_secret}".encode(),
        ):
            raise HTTPException(
                status_code=401,
                detail="Workload authentication required",
            )
        if not re.fullmatch(
            r"qwenpaw-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}",
            client_id,
        ):
            return {"active": False}
        user = await run_in_threadpool(
            auth.current_workload_user,
            UUID(client_id[8:]).hex,
        )
        delivery_scoped = (
            delivery_run is not None
            or gitlab_project is not None
            or gitlab_change
            or gitlab_source
            or gitlab_endpoint is not None
            or gitlab_observe
            or gitlab_legacy_pipeline is not None
        )
        if oa_execution_endpoint is not None and (
            delivery_scoped
            or operation != "policy"
            or not access.settings.eac_oa_processing_enabled
            or oa_execution_endpoint != access.endpoints.get("oa")
        ):
            return {"active": False}
        if delivery_scoped:
            if (
                operation != "policy"
                or user is None
                or gitlab_run_policy is None
                or delivery_run is None
                or gitlab_project is None
                or gitlab_source
                and (not gitlab_change or gitlab_observe)
                or gitlab_legacy_pipeline is not None
                and (not gitlab_observe or gitlab_change)
                or not re.fullmatch(QUERY_ID_PATTERN, delivery_run)
                or not re.fullmatch(PROJECT_ID_PATTERN, gitlab_project)
                or not await run_in_threadpool(
                    gitlab_run_policy,
                    user,
                    delivery_run,
                    gitlab_project,
                    "change" if gitlab_change else "verify",
                    gitlab_source,
                    gitlab_endpoint,
                    gitlab_observe,
                    gitlab_legacy_pipeline,
                )
            ):
                return {"active": False}
        return (
            {"active": True, "generation": access.generation(user)}
            if user
            else {"active": False}
        )

    @router.get("/api/hub/enterprise/knowledge/bases")
    async def knowledge_bases(
        response: Response,
        session: HubSession = Depends(require_session),
    ):
        response.headers["Cache-Control"] = "private, no-store"
        return await access.bases(session)

    @router.get("/api/hub/enterprise/knowledge/catalog")
    async def knowledge_catalog(
        response: Response,
        q: Annotated[str, Query(max_length=100)] = "",
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=50)] = 20,
        session: HubSession = Depends(require_session),
    ) -> dict:
        query = q.strip().casefold()
        visible = await access.bases(session)
        matches = [
            entry
            for entry in visible
            if not query
            or any(
                query in entry[field].casefold()
                for field in ("id", "name", "description")
            )
        ]
        matches.sort(key=lambda entry: (entry["name"].casefold(), entry["id"]))
        items = matches[offset : offset + limit]
        next_offset = offset + len(items)
        response.headers["Cache-Control"] = "private, no-store"
        return {
            "items": items,
            "total": len(matches),
            "next_offset": next_offset if next_offset < len(matches) else None,
        }

    @router.post("/api/hub/enterprise/knowledge/search")
    async def knowledge_search(
        body: KnowledgeQuery,
        session: HubSession = Depends(require_session),
    ):
        return await access.search(session, body)

    @router.post("/api/hub/enterprise/knowledge/plan")
    async def knowledge_plan(
        body: KnowledgeExcerptQuery,
        response: Response,
        session: HubSession = Depends(require_session),
    ):
        response.headers["Cache-Control"] = "private, no-store"
        return await access.plan_excerpts(session, body)

    @router.post("/api/hub/enterprise/jira/query")
    async def jira(
        body: JiraQuery,
        response: Response,
        session: HubSession = Depends(require_session),
    ):
        return await record_console_read(
            operations,
            session.user,
            response,
            "jira",
            lambda: access.query_jira(session, body),
        )

    @router.get(
        "/api/hub/enterprise/jira/projects",
        dependencies=[Depends(private_response)],
    )
    async def projects(session: HubSession = Depends(require_session)):
        return await access.jira_projects(session)

    @router.get(
        "/api/hub/enterprise/gitlab/projects",
        dependencies=[Depends(private_response)],
    )
    async def gitlab_projects(
        session: HubSession = Depends(require_session),
    ) -> list[dict]:
        return await access.gitlab_projects(session)

    @router.get("/api/hub/enterprise/gitlab/projects/{project}")
    async def gitlab_project(
        project: GitLabProjectId,
        response: Response,
        session: HubSession = Depends(require_session),
    ) -> GitLabProjectSummary:
        return await record_console_read(
            operations,
            session.user,
            response,
            "gitlab",
            lambda: access.gitlab_project(session, project),
        )

    @router.post("/api/hub/enterprise/gitlab/merge-requests")
    async def gitlab_merge_requests(
        body: GitLabMergeRequestQuery,
        response: Response,
        session: HubSession = Depends(require_session),
    ) -> GitLabMergeRequestPage:
        return await record_console_read(
            operations,
            session.user,
            response,
            "gitlab",
            lambda: access.gitlab_merge_requests(session, body),
        )

    @router.get(
        "/api/hub/enterprise/gitlab/projects/{project}/merge-requests/{iid}",
    )
    async def gitlab_merge_detail(
        project: GitLabProjectId,
        iid: GitLabProjectId,
        response: Response,
        session: HubSession = Depends(require_session),
    ) -> GitLabMergeDetail:
        return await record_console_read(
            operations,
            session.user,
            response,
            "gitlab",
            lambda: access.gitlab_merge_detail(session, project, iid),
        )

    @router.post("/api/hub/enterprise/gitlab/pipelines")
    async def gitlab_pipelines(
        body: GitLabPipelineQuery,
        response: Response,
        session: HubSession = Depends(require_session),
    ) -> GitLabPipelinePage:
        return await record_console_read(
            operations,
            session.user,
            response,
            "gitlab",
            lambda: access.gitlab_pipelines(session, body),
        )

    @router.get(
        "/api/hub/enterprise/gitlab/favorites",
        dependencies=[Depends(private_response)],
    )
    async def list_gitlab_favorites(
        session: HubSession = Depends(require_session),
    ) -> dict:
        rows = await run_in_threadpool(
            favorite_store().list,
            session.user.user_id,
        )
        if not rows:
            return {"items": []}
        try:
            granted = {
                item["project_id"]
                for item in await access.gitlab_projects(session)
            }
        except HTTPException as error:
            if error.status_code == 403:
                granted = set()
            elif error.status_code in (429, 502, 503, 504):
                return {
                    "items": [
                        {**row, "status": "unconfirmed"} for row in rows
                    ],
                }
            else:
                raise
        return {
            "items": [
                {
                    **row,
                    "status": "available"
                    if row["project_id"] in granted
                    else "not_granted",
                }
                for row in rows
            ],
        }

    async def granted_gitlab_project(
        project: str,
        session: HubSession,
    ) -> dict:
        for item in await access.gitlab_projects(session):
            if item["project_id"] == project:
                return item
        raise HTTPException(403, "GitLab project unavailable")

    @router.post(
        "/api/hub/enterprise/gitlab/favorites/import",
        dependencies=[Depends(private_response)],
    )
    async def import_gitlab_favorites(
        session: HubSession = Depends(require_session),
    ) -> dict:
        if old_favorites is None:
            raise HTTPException(
                404, "GitLab favorite import is not configured"
            )
        owner = session.user.user_id
        rows = await run_in_threadpool(old_favorites.list, owner)
        if not rows:
            return {"added": 0}
        projects = {
            item["project_id"]
            for item in await access.gitlab_projects(session)
        }
        rows = [row for row in rows if row["project_id"] in projects]
        return {
            "added": await run_in_threadpool(
                favorite_store().copy, owner, rows
            )
        }

    @router.put(
        "/api/hub/enterprise/gitlab/favorites/{project}",
        status_code=204,
    )
    async def save_gitlab_favorite(
        project: GitLabProjectId,
        session: HubSession = Depends(require_session),
    ) -> None:
        store = favorite_store()
        await granted_gitlab_project(project, session)
        await run_in_threadpool(store.save, session.user.user_id, project)

    @router.post(
        "/api/hub/enterprise/gitlab/favorites/{project}/open",
        dependencies=[Depends(private_response)],
    )
    async def open_gitlab_favorite(
        project: GitLabProjectId,
        session: HubSession = Depends(require_session),
    ) -> dict:
        rows = await run_in_threadpool(
            favorite_store().list,
            session.user.user_id,
        )
        if all(row["project_id"] != project for row in rows):
            raise HTTPException(404, "GitLab favorite unavailable")
        return await granted_gitlab_project(project, session)

    @router.delete(
        "/api/hub/enterprise/gitlab/favorites/{project}",
        status_code=204,
    )
    def delete_gitlab_favorite(
        project: GitLabProjectId,
        session: HubSession = Depends(require_session),
    ) -> None:
        favorite_store().delete(session.user.user_id, project)

    @router.post("/api/hub/enterprise/jira/search")
    async def search_jira(
        body: JiraSearch,
        response: Response,
        session: HubSession = Depends(require_session),
    ) -> JiraSearchPage:
        return await record_console_read(
            operations,
            session.user,
            response,
            "jira",
            lambda: access.search_jira(session, body),
        )

    @router.get("/api/hub/enterprise/oa/work-orders/{order_id}")
    async def work_order(
        order_id: OrderId,
        response: Response,
        session: HubSession = Depends(require_session),
    ):
        return await record_console_read(
            operations,
            session.user,
            response,
            "oa",
            lambda: access.query_oa(session, order_id),
        )

    @router.post("/api/hub/enterprise/oa/work-orders/{order_id}/decisions")
    async def decide(
        order_id: OrderId,
        body: Decision,
        gateway: OAGateway | None = None,
        session: HubSession = Depends(require_session),
    ):
        require_current_oa(gateway)
        arguments = {"asset_id": order_id, **body.model_dump(mode="json")}
        if archive_history is not None and legacy_oa:
            await persist_oa_arguments(session, arguments)
        elif legacy_oa:
            await reject_sealed_oa(
                str(body.request_key), session, order_id, body.expected_version
            )
        return await access.tool(
            session,
            "oa",
            "process_oa_work_order",
            arguments,
        )

    @router.get(
        "/api/hub/enterprise/oa/requests",
        dependencies=[Depends(private_response)],
    )
    def requests(
        before: UUID4 | None = None,
        limit: int = Query(default=20, ge=1, le=50),
        order_id: OrderId | None = None,
        gateway: OAGateway | None = None,
        session: HubSession = Depends(require_session),
    ):
        return request_store(gateway).list(
            session.user.user_id,
            str(before) if before else None,
            limit,
            order_id,
        )

    @router.post("/api/hub/enterprise/oa/requests")
    async def create_request(
        body: OARequest,
        gateway: OAGateway | None = None,
        session: HubSession = Depends(require_session),
    ):
        require_current_oa(gateway)
        arguments = {
            "asset_id": body.order_id,
            **body.model_dump(mode="json", exclude={"order_id", "retry_of"}),
        }
        retry_of = str(body.retry_of) if body.retry_of else None
        if retry_of is not None:
            arguments.update(
                await check_reapplication(body, session, retry_of)
            )
        inserted = await persist_oa_arguments(session, arguments, retry_of)
        if not inserted and not eac_processing:
            return await oa_status(str(body.request_key), session)
        if oa_submit_only:
            return await submit_oa_approval(arguments, session)
        return await access.tool(
            session,
            "oa",
            "process_oa_work_order",
            arguments,
        )

    async def check_reapplication(
        body: OARequest,
        session: HubSession,
        retry_of: str,
    ) -> dict:
        await reject_sealed_oa(retry_of, session)
        if not oa_submit_only:
            raise HTTPException(404, "Linked OA reapplication is not enabled")
        new_key = str(body.request_key)
        if new_key == retry_of:
            raise HTTPException(409, "A new request key is required")
        prior = await stored_oa_arguments(retry_of, session)
        if (
            prior["asset_id"] != body.order_id
            or prior["action"] != body.action
        ):
            raise HTTPException(
                409,
                "Original work order and action must match",
            )
        successor = await run_in_threadpool(
            request_store().successor,
            session.user.user_id,
            retry_of,
        )
        if successor == new_key:
            if eac_processing:
                stored = await stored_oa_arguments(new_key, session)
                return {
                    "previous_invocation_id": stored["previous_invocation_id"],
                    "previous_application": stored["previous_application"],
                }
            return {}
        if successor is not None:
            raise HTTPException(
                409,
                "OA request already has a linked reapplication",
            )
        status = await oa_status(retry_of, session)
        state = status.get("state")
        may_reapply = (
            state == "EXPIRED"
            or (eac_processing and state == "WITHDRAWN")
            or (
                state == "RECONCILED"
                and status.get("reconciliation") == "NOT_APPLIED"
            )
        )
        if not _matching_oa_status(status, body.order_id) or not may_reapply:
            raise HTTPException(
                409,
                "OA reapplication requires expiry or confirmed non-execution",
            )
        current = await access.query_oa(session, body.order_id)
        if (
            current.get("asset_id") != body.order_id
            or current.get("status") != "PENDING"
            or type(current.get("version")) is not int
            or current["version"] != body.expected_version
        ):
            raise HTTPException(
                409,
                "Refresh the OA work order before reapplying",
            )
        if not eac_processing:
            return {}
        previous = {
            "expected_version": prior["expected_version"],
            "comment": prior["comment"],
        }
        if "previous_invocation_id" in prior:
            previous["previous_invocation_id"] = prior[
                "previous_invocation_id"
            ]
        return {
            "previous_invocation_id": status["id"],
            "previous_application": previous,
        }

    @router.get(
        "/api/hub/enterprise/oa/requests/follow-up",
        dependencies=[Depends(private_response)],
    )
    async def oa_follow_up(
        before: UUID4 | None = None,
        limit: int = Query(default=20, ge=1, le=20),
        order_id: OrderId | None = None,
        gateway: OAGateway | None = None,
        session: HubSession = Depends(require_session),
    ) -> dict:
        store = request_store(gateway)
        owner = session.user.user_id
        cursor = str(before) if before else None
        if cursor:
            row = await run_in_threadpool(store.summary, owner, cursor)
            if row is None or (order_id and row["order_id"] != order_id):
                raise HTTPException(404, "OA follow-up cursor not found")
        page = await run_in_threadpool(
            store.list,
            owner,
            cursor,
            limit,
            order_id,
        )
        owned = {
            item["request_key"]: item["order_id"] for item in page["items"]
        }
        statuses = await collect_oa_statuses(
            list(owned),
            owned,
            True,
            session,
            include_follow_up_reason=True,
            gateway=gateway,
        )
        return follow_up_page(page, statuses, datetime.now(timezone.utc))

    @router.get(
        "/api/hub/enterprise/oa/requests/{request_key}",
        dependencies=[Depends(private_response)],
    )
    async def status(
        request_key: UUID4,
        gateway: OAGateway | None = None,
        session: HubSession = Depends(require_session),
    ):
        return await oa_status(str(request_key), session, gateway)

    @router.get("/api/hub/enterprise/oa/requests/{request_key}/metadata")
    def request_metadata(
        request_key: UUID4,
        response: Response,
        gateway: OAGateway | None = None,
        session: HubSession = Depends(require_session),
    ) -> dict:
        result = request_store(gateway).summary(
            session.user.user_id,
            str(request_key),
        )
        if result is None:
            raise HTTPException(404, "OA request unavailable")
        response.headers["Cache-Control"] = "private, no-store"
        return result

    @router.get(
        "/api/hub/enterprise/oa/requests/{request_key}/status-receipt",
        response_model_exclude_none=True,
    )
    async def status_receipt(
        request_key: UUID4,
        response: Response,
        include_timeline: bool = False,
        gateway: OAGateway | None = None,
        session: HubSession = Depends(require_session),
    ) -> OAStatusReceipt:
        key = str(request_key)
        summary = await run_in_threadpool(
            request_store(gateway).summary,
            session.user.user_id,
            key,
        )
        if summary is None:
            raise HTTPException(404, "OA request unavailable")
        events = (
            (
                await read_oa_timeline(
                    key, summary["order_id"], session, gateway
                )
            ).events
            if include_timeline
            else None
        )
        current = await oa_status(key, session, gateway)
        state = current.get("state")
        if (
            not _matching_oa_status(current, summary["order_id"])
            or state not in _OA_STATES
            or (current.get("id") is None and not current.get("archived_at"))
        ):
            raise HTTPException(502, "OA status does not match the request")
        receipt = current.get("receipt")
        try:
            result = OAStatusReceipt(
                request_key=request_key,
                approval_id=current.get("id"),
                order_id=summary["order_id"],
                action=summary["action"],
                expected_version=summary["expected_version"],
                state=state,
                observed_at=datetime.now(timezone.utc),
                expires_at=current.get("expires_at"),
                events=events,
                reconciliation=(
                    current.get("reconciliation")
                    if state == "RECONCILED"
                    else None
                ),
                receipt_outcome=(
                    receipt.get("outcome")
                    if state == "SUCCEEDED" and isinstance(receipt, dict)
                    else None
                ),
                receipt_id=(
                    current.get("receipt_id")
                    if (gateway or active_oa_gateway) == "eac"
                    else receipt.get("receipt_id")
                    if current.get("archived_at") and receipt
                    else None
                ),
                gateway=gateway,
                archived_at=current.get("archived_at"),
                original_state=current.get("original_state"),
                reviewed_at=current.get("reviewed_at"),
            )
        except ValidationError as error:
            raise HTTPException(502, "Invalid OA status receipt") from error
        response.headers["Cache-Control"] = "private, no-store"
        response.headers[
            "Content-Disposition"
        ] = f'attachment; filename="oa-status-{key}.json"'
        return result

    @router.get("/api/hub/enterprise/oa/requests/{request_key}/timeline")
    async def request_timeline(
        request_key: UUID4,
        response: Response,
        gateway: OAGateway | None = None,
        session: HubSession = Depends(require_session),
    ) -> OATimeline:
        key = str(request_key)
        owned = await run_in_threadpool(
            request_store(gateway).order_ids,
            session.user.user_id,
            [key],
        )
        if key not in owned:
            raise HTTPException(404, "OA request unavailable")
        result = await read_oa_timeline(key, owned[key], session, gateway)
        response.headers["Cache-Control"] = "private, no-store"
        return result

    async def collect_oa_statuses(
        keys: list[str],
        owned: dict[str, str],
        include_deadline: bool,
        session: HubSession,
        *,
        include_follow_up_reason: bool = False,
        gateway: OAGateway | None = None,
    ) -> list[dict[str, str]]:
        statuses: dict[str, dict[str, str]] = {}

        async def check(key: str, order_id: str) -> None:
            try:
                async with oa_status_slots:
                    current = await oa_status(key, session, gateway)
            except HTTPException as error:
                state = (
                    "UNAVAILABLE"
                    if error.status_code in (401, 403, 404)
                    else "CHECK_FAILED"
                )
                statuses[key] = {"state": state}
                return
            state = current.get("state")
            if _matching_oa_status(current, order_id) and state in _OA_STATES:
                status = {"state": state}
                if include_follow_up_reason:
                    receipt = current.get("receipt")
                    if (
                        state == "SUCCEEDED"
                        and isinstance(receipt, dict)
                        and receipt.get("outcome") == "STALE"
                    ):
                        status["reason"] = "stale_receipt"
                    elif (
                        state == "RECONCILED"
                        and current.get("reconciliation") == "NOT_APPLIED"
                    ):
                        status["reason"] = "not_applied"
                deadline = current.get("expires_at")
                if (
                    include_deadline
                    and state in ("PENDING", "APPROVED", "EXPIRED")
                    and isinstance(deadline, str)
                ):
                    try:
                        status["expires_at"] = _OA_DEADLINE.validate_python(
                            deadline,
                        ).isoformat()
                    except ValidationError:
                        pass  # Preserve the confirmed state on older gateways.
                statuses[key] = status

        try:
            async with asyncio.timeout(12):
                await asyncio.gather(
                    *(check(key, order_id) for key, order_id in owned.items()),
                )
        except TimeoutError:
            # Return completed reads. Pending ones stay unconfirmed.
            pass
        return [
            {
                "request_key": key,
                **statuses.get(
                    key,
                    {
                        "state": "CHECK_FAILED"
                        if key in owned
                        else "UNAVAILABLE",
                    },
                ),
            }
            for key in keys
        ]

    @router.post(
        "/api/hub/enterprise/oa/requests/statuses",
        dependencies=[Depends(private_response)],
    )
    async def request_statuses(
        body: OAStatusQuery,
        gateway: OAGateway | None = None,
        session: HubSession = Depends(require_session),
    ) -> dict:
        keys = list(dict.fromkeys(str(key) for key in body.request_keys))
        owned = await run_in_threadpool(
            request_store(gateway).order_ids,
            session.user.user_id,
            keys,
        )
        return {
            "items": await collect_oa_statuses(
                keys,
                owned,
                body.include_deadline,
                session,
                gateway=gateway,
            ),
        }

    @router.post("/api/hub/enterprise/oa/requests/{request_key}/resubmit")
    async def resubmit(
        request_key: UUID4,
        response: Response,
        gateway: OAGateway | None = None,
        session: HubSession = Depends(require_session),
    ):
        require_current_oa(gateway)
        await reject_sealed_oa(str(request_key), session)
        if not oa_submit_only:
            raise HTTPException(404, "OA approval resubmission is not enabled")
        response.headers["Cache-Control"] = "private, no-store"
        arguments = await stored_oa_arguments(str(request_key), session)
        await check_stored_oa_write(arguments, session)
        return await submit_oa_approval(arguments, session)

    @router.post("/api/hub/enterprise/oa/requests/{request_key}/withdraw")
    async def withdraw(
        request_key: UUID4,
        response: Response,
        gateway: OAGateway | None = None,
        session: HubSession = Depends(require_session),
    ):
        require_current_oa(gateway)
        await reject_sealed_oa(str(request_key), session)
        if not oa_withdrawal:
            raise HTTPException(404, "OA approval withdrawal is not enabled")
        response.headers["Cache-Control"] = "private, no-store"
        key = str(request_key)
        original = await stored_oa_arguments(key, session)
        if eac_processing:
            current = await access.eac_oa_application(
                session, original, EAC_OA_WITHDRAW
            )
            if current["state"] != "WITHDRAWN":
                raise HTTPException(
                    502, "OA approval withdrawal could not be confirmed"
                )
            return current
        asset = original["asset_id"]
        reply = await access.rpc(
            session,
            "oa",
            _MCP_WRITE_WITHDRAW,
            None,
            {
                "name": "process_oa_work_order",
                "request_key": key,
                "asset_id": asset,
            },
        )
        data = reply.get("structuredContent")
        if isinstance(data, dict) and reply.get("isError") is True:
            code = data.get("code")
            if code in ("CAPABILITY_UNAVAILABLE", "FORBIDDEN", "NOT_FOUND"):
                raise HTTPException(403, "OA approval withdrawal denied")
            if code in (
                "WRITE_WITHDRAWAL_CONFLICT",
                "WRITE_REQUEST_STALE",
                "STATE_CONFLICT",
            ):
                raise HTTPException(
                    409,
                    "OA approval can no longer be withdrawn",
                )
        summary = _oa_write_summary(reply, asset)
        if summary is None or summary["state"] != "WITHDRAWN":
            raise HTTPException(
                502,
                "OA approval withdrawal could not be confirmed",
            )
        return summary

    @router.post(
        "/api/hub/enterprise/oa/requests/{request_key}/request-reconciliation",
    )
    async def request_reconciliation(
        request_key: UUID4,
        response: Response,
        gateway: OAGateway | None = None,
        session: HubSession = Depends(require_session),
    ) -> OAReconciliationRequestResult:
        require_current_oa(gateway)
        await reject_sealed_oa(str(request_key), session)
        if not oa_reconciliation:
            raise HTTPException(
                404,
                "OA reconciliation requests are not enabled",
            )
        key = str(request_key)
        original = await stored_oa_arguments(key, session)
        asset = original["asset_id"]
        if eac_processing:
            data = await access.eac_oa_application(
                session, original, EAC_OA_RECONCILE
            )
        else:
            reply = await access.rpc(
                session,
                "oa",
                _MCP_WRITE_RECONCILIATION_REQUEST,
                None,
                {
                    "name": "process_oa_work_order",
                    "request_key": key,
                    "asset_id": asset,
                },
            )
            data = reply.get("structuredContent")
            if isinstance(data, dict) and reply.get("isError") is True:
                code = data.get("code")
                if code in (
                    "CAPABILITY_UNAVAILABLE",
                    "FORBIDDEN",
                    "NOT_FOUND",
                ):
                    raise HTTPException(
                        403, "OA reconciliation request denied"
                    )
                if code in (
                    "WRITE_RECONCILIATION_NOT_NEEDED",
                    "WRITE_REQUEST_STALE",
                    "STATE_CONFLICT",
                ):
                    raise HTTPException(
                        409,
                        "OA request no longer needs reconciliation",
                    )
            if _oa_write_summary(reply, asset) is None:
                raise HTTPException(
                    502,
                    "OA reconciliation request could not be confirmed",
                )
        try:
            result = OAReconciliationRequestResult.model_validate(data)
        except ValidationError as error:
            raise HTTPException(
                502,
                "Invalid OA reconciliation request response",
            ) from error
        response.headers["Cache-Control"] = "private, no-store"
        return result

    @router.post("/api/hub/enterprise/oa/requests/{request_key}/resume")
    async def resume(
        request_key: UUID4,
        gateway: OAGateway | None = None,
        session: HubSession = Depends(require_session),
    ):
        require_current_oa(gateway)
        await reject_sealed_oa(str(request_key), session)
        key = str(request_key)
        arguments = await stored_oa_arguments(key, session)
        current = await oa_status(key, session)
        if not _matching_oa_status(current, arguments["asset_id"]):
            raise HTTPException(
                status_code=409,
                detail="OA request does not match the original order",
            )
        if eac_processing or current.get("state") == "SUCCEEDED":
            return current
        if current.get("state") != "APPROVED":
            raise HTTPException(
                status_code=409,
                detail="OA request is not approved for execution",
            )
        await check_stored_oa_write(arguments, session)
        return await access.tool(
            session,
            "oa",
            "process_oa_work_order",
            arguments,
        )

    if legacy_archives is not None and require_admin is not None:
        router.include_router(
            legacy_archive_router(
                legacy_archives, require_admin, capture_legacy, publish_gitlab
            )
        )
    return router
