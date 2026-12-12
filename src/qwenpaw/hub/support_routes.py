"""Hub API for employee cases and administrator triage."""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, UUID4, model_validator

from .auth import HubUser
from .database import utc_now
from .operations import HubOperationsStore
from .support_cases import (
    AdminCaseUpdate,
    CaseAssignment,
    CaseOrder,
    CaseReason,
    CaseService,
    CaseState,
    EmployeeCaseUpdate,
    NewSupportCase,
    ReminderBatch,
    SupportCaseStore,
)
from .support_inbox import AcknowledgeNotices, Number, SupportInbox


class CaseFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    before: UUID4 | None = None
    limit: int = Field(default=20, ge=1, le=50)
    state: CaseState | None = None
    service: CaseService | None = None
    reason: CaseReason | None = None
    since: date | None = None
    until: date | None = None
    needs_reply: bool | None = None
    order: CaseOrder = "newest"
    min_reply_hours: int | None = Field(default=None, ge=1, le=720)

    @model_validator(mode="after")
    def validate_filters(self) -> CaseFilters:
        if self.since and self.until and self.since > self.until:
            raise ValueError("Start date must not follow end date")
        if self.needs_reply is False and (
            self.order == "oldest_reply" or self.min_reply_hours is not None
        ):
            raise ValueError(
                "Reply aging requires cases with a pending follow-up"
            )
        return self

    def parameters(self) -> dict:
        filters = self.model_dump(mode="json")
        if self.until:
            filters["until"] = self.until.isoformat() + "Z"
        return filters


class AdminCaseFilters(CaseFilters):
    assignment: CaseAssignment | None = None
    reminder_ready: bool | None = None

    @model_validator(mode="after")
    def validate_reminder_filters(self) -> AdminCaseFilters:
        if self.reminder_ready and (
            self.needs_reply is False or self.assignment == "unassigned"
        ):
            raise ValueError(
                "Reminder readiness requires an assigned, pending follow-up"
            )
        return self


def support_case_router(
    operations: HubOperationsStore, require_user, require_admin
) -> APIRouter:
    cases = SupportCaseStore(operations.database_path)
    inbox = SupportInbox(operations.database_path)

    def private_response(response: Response) -> None:
        response.headers["Cache-Control"] = "private, no-store"

    router = APIRouter(
        prefix="/api/hub", dependencies=[Depends(private_response)]
    )
    employee_path = "/enterprise/me/support-cases"
    admin_path = "/admin/enterprise/support-cases"
    employee_inbox = "/enterprise/me/support-inbox"
    admin_inbox = "/admin/enterprise/support-inbox"

    def linked_receipt(key: UUID4, user: HubUser, *, admin: bool) -> dict:
        pointer = cases.receipt_pointer(user.user_id, str(key), admin=admin)
        receipt = (
            operations.enterprise_query_receipt(*pointer) if pointer else None
        )
        if receipt is None:
            raise HTTPException(404, "Query receipt unavailable")
        return receipt

    @router.post(employee_path, status_code=201)
    def create(
        body: NewSupportCase,
        response: Response,
        user: HubUser = Depends(require_user),
    ) -> dict:
        item, created = cases.create(user.user_id, body)
        response.status_code = 201 if created else 200
        response.headers[
            "Location"
        ] = f"/api/hub{employee_path}/{item['case_id']}"
        return item

    @router.get(employee_path)
    def employee_list(
        filters: Annotated[CaseFilters, Query()],
        user: HubUser = Depends(require_user),
    ) -> dict:
        return cases.list(user.user_id, admin=False, **filters.parameters())

    @router.get(employee_path + "/{key}")
    def employee_detail(
        key: UUID4, user: HubUser = Depends(require_user)
    ) -> dict:
        return cases.detail(user.user_id, str(key), admin=False)

    @router.post(employee_path + "/{key}/transition")
    def employee_update(
        key: UUID4,
        body: EmployeeCaseUpdate,
        user: HubUser = Depends(require_user),
    ) -> dict:
        return cases.update(user.user_id, str(key), body)

    @router.get(employee_path + "/{key}/receipt")
    def employee_receipt(
        key: UUID4, user: HubUser = Depends(require_user)
    ) -> dict:
        return linked_receipt(key, user, admin=False)

    @router.get(employee_path + "/{key}/download")
    def employee_export(
        key: UUID4, response: Response, user: HubUser = Depends(require_user)
    ) -> dict:
        item = cases.detail(user.user_id, str(key), admin=False)
        response.headers[
            "Content-Disposition"
        ] = f'attachment; filename="enterprise-support-{key}.json"'
        return {
            "format": "qwenpaw.enterprise.support-case.v1",
            "exported_at": utc_now(),
            "case": item,
        }

    @router.get(admin_path)
    def administrator_list(
        filters: Annotated[AdminCaseFilters, Query()],
        user: HubUser = Depends(require_admin),
    ) -> dict:
        return cases.list(user.user_id, admin=True, **filters.parameters())

    @router.post(admin_path + "/reminders")
    def administrator_send_reminders(
        body: ReminderBatch,
        user: HubUser = Depends(require_admin),
    ) -> dict:
        return cases.send_reminders(user.user_id, body)

    @router.get(admin_path + "/summary")
    def administrator_summary(
        days: Annotated[int, Query(ge=1, le=30)] = 7,
        _: HubUser = Depends(require_admin),
    ) -> dict:
        return cases.report(days, datetime.now(timezone.utc))

    @router.get(admin_path + "/assignees")
    def administrator_assignees(
        q: Annotated[str, Query(max_length=80)] = "",
        user: HubUser = Depends(require_admin),
    ) -> dict:
        return {"items": cases.assignees(user.user_id, q)}

    @router.get(admin_path + "/summary/download")
    def administrator_export(
        response: Response,
        days: Annotated[int, Query(ge=1, le=30)] = 7,
        _: HubUser = Depends(require_admin),
    ) -> dict:
        report = cases.report(days, datetime.now(timezone.utc))
        response.headers[
            "Content-Disposition"
        ] = f'attachment; filename="enterprise-support-summary-{report["through_date"]}.json"'
        return {"format": "qwenpaw.enterprise.support-summary.v1", **report}

    @router.get(admin_path + "/{key}")
    def administrator_detail(
        key: UUID4, user: HubUser = Depends(require_admin)
    ) -> dict:
        return cases.detail(user.user_id, str(key), admin=True)

    @router.get(admin_path + "/{key}/receipt")
    def administrator_receipt(
        key: UUID4, user: HubUser = Depends(require_admin)
    ) -> dict:
        return linked_receipt(key, user, admin=True)

    @router.post(admin_path + "/{key}/transition")
    def administrator_update(
        key: UUID4,
        body: AdminCaseUpdate,
        user: HubUser = Depends(require_admin),
    ) -> dict:
        return cases.update(user.user_id, str(key), body)

    @router.get(employee_inbox)
    def employee_notifications(
        before: Number | None = None,
        limit: Annotated[int, Query(ge=1, le=50)] = 20,
        unread_only: bool = False,
        user: HubUser = Depends(require_user),
    ) -> dict:
        return inbox.listing(
            user.user_id,
            "employee",
            unread_only=unread_only,
            before=before,
            limit=limit,
        )

    @router.get(admin_inbox)
    def administrator_notifications(
        before: Number | None = None,
        limit: Annotated[int, Query(ge=1, le=50)] = 20,
        unread_only: bool = False,
        user: HubUser = Depends(require_admin),
    ) -> dict:
        return inbox.listing(
            user.user_id,
            "admin",
            unread_only=unread_only,
            before=before,
            limit=limit,
        )

    @router.post(employee_inbox + "/read")
    def employee_acknowledge(
        body: AcknowledgeNotices,
        user: HubUser = Depends(require_user),
    ) -> dict:
        return inbox.acknowledge(user.user_id, "employee", body.ids)

    @router.post(admin_inbox + "/read")
    def administrator_acknowledge(
        body: AcknowledgeNotices,
        user: HubUser = Depends(require_admin),
    ) -> dict:
        return inbox.acknowledge(user.user_id, "admin", body.ids)

    return router
