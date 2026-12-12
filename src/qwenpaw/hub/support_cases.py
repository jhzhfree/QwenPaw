"""Employee-owned enterprise support cases and their transactionally ordered events."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    UUID4,
    model_validator,
)

from ..enterprise_chat import QUERY_ID_PATTERN
from .database import connect_hub_database, utc_now

CaseService = Literal["general", "knowledge", "jira", "oa", "gitlab"]
CaseReason = Literal["access", "unavailable", "incorrect_result", "other"]
CaseState = Literal["open", "assigned", "resolved", "withdrawn"]
CaseResolution = Literal["restored", "policy_explained", "duplicate", "closed"]
CaseAssignment = Literal["mine", "unassigned"]
_CASE_LIMIT = 20

_CASE_SELECT = """
    SELECT c.*, owner.username AS owner_username, assignee.username AS assignee_username
    FROM hub_support_cases AS c
    JOIN hub_users AS owner ON owner.user_id = c.owner_user_id
    LEFT JOIN hub_users AS assignee
      ON assignee.user_id = c.assignee_user_id AND assignee.role = 'admin' AND assignee.disabled = 0
"""


class NewSupportCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: UUID4
    service: CaseService
    reason: CaseReason
    query_id: Annotated[
        str, StringConstraints(pattern=QUERY_ID_PATTERN)
    ] | None = None


class EmployeeCaseUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["withdraw", "reopen"]
    revision: int = Field(ge=1, strict=True)


class AdminCaseUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["claim", "release", "resolve"]
    revision: int = Field(ge=1, strict=True)
    resolution: CaseResolution | None = None

    @model_validator(mode="after")
    def require_resolution(self) -> AdminCaseUpdate:
        if (self.action == "resolve") != (self.resolution is not None):
            raise ValueError(
                "Resolution is required only when resolving a support case"
            )
        return self


def _not_found() -> HTTPException:
    return HTTPException(404, "Support case unavailable")


class SupportCaseStore:
    def __init__(self, database: Path):
        self.database = database

    @staticmethod
    def _row(db, key: str):
        return db.execute(
            _CASE_SELECT + " WHERE c.case_id = ?", (key,)
        ).fetchone()

    @staticmethod
    def _project(row, *, admin_id: str | None = None) -> dict:
        result = {
            name: row[name]
            for name in (
                "case_id",
                "service",
                "reason",
                "state",
                "query_id",
                "resolution",
                "revision",
                "created_at",
                "updated_at",
            )
        }
        if admin_id is not None:
            result["owner_username"] = row["owner_username"]
            result["assignee_username"] = row["assignee_username"]
            result["assigned_to_me"] = (
                row["assignee_username"] is not None
                and row["assignee_user_id"] == admin_id
            )
        return result

    @staticmethod
    def _check_limit(db, owner: str) -> None:
        active = db.execute(
            "SELECT COUNT(*) FROM hub_support_cases WHERE owner_user_id = ? AND state IN ('open', 'assigned')",
            (owner,),
        ).fetchone()[0]
        if active >= _CASE_LIMIT:
            raise HTTPException(409, "Active support case limit reached")

    @staticmethod
    def _link_receipt(db, owner: str, case: NewSupportCase) -> None:
        if case.query_id is None:
            return
        rows = db.execute(
            """
            SELECT action, json_extract(detail_json, '$.source') AS source,
                json_extract(detail_json, '$.service') AS service
            FROM hub_audit_events
            WHERE actor_user_id = ? AND resource_id = ? AND resource_type = 'enterprise_query'
              AND action IN ('enterprise.query', 'enterprise.read')
            """,
            (owner, case.query_id),
        ).fetchall()
        summaries = [
            row for row in rows if row["action"] == "enterprise.query"
        ]
        if not summaries:
            raise HTTPException(404, "Query receipt unavailable")
        if case.service != "general" and not any(
            row["service"] == case.service
            if row["action"] == "enterprise.read"
            else row["source"] == f"{case.service}_console"
            for row in rows
        ):
            raise HTTPException(
                422,
                "The query receipt does not belong to the selected service",
            )

    @staticmethod
    def _event(
        db,
        key: str,
        revision: int,
        action: str,
        role: str,
        actor: str,
        resolution: str | None,
        now: str,
    ):
        db.execute(
            """
            INSERT INTO hub_support_case_events
                (case_id, revision, action, actor_role, actor_user_id, resolution, occurred_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (key, revision, action, role, actor, resolution, now),
        )

    def create(self, owner: str, body: NewSupportCase) -> tuple[dict, bool]:
        key = str(body.case_id)
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN IMMEDIATE")
            current = self._row(db, key)
            if current is not None:
                if current["owner_user_id"] != owner:
                    raise _not_found()
                if (
                    current["service"],
                    current["reason"],
                    current["query_id"],
                ) != (body.service, body.reason, body.query_id):
                    raise HTTPException(
                        409, "Support case identifier is already in use"
                    )
                return self._project(current), False
            self._link_receipt(db, owner, body)
            self._check_limit(db, owner)
            now = utc_now()
            db.execute(
                """
                INSERT INTO hub_support_cases
                    (case_id, owner_user_id, service, reason, query_id, state, revision, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, 'open', 1, ?, ?)
                """,
                (
                    key,
                    owner,
                    body.service,
                    body.reason,
                    body.query_id,
                    now,
                    now,
                ),
            )
            self._event(db, key, 1, "create", "employee", owner, None, now)
            return self._project(self._row(db, key)), True

    def list(
        self,
        actor: str,
        *,
        admin: bool,
        before: str | None,
        limit: int,
        state: str | None,
        service: str | None,
        reason: str | None,
        assignment: str | None = None,
        since: str | None = None,
        until: str | None = None,
    ) -> dict:
        clauses, params = [], []
        if not admin:
            clauses.append("c.owner_user_id = ?")
            params.append(actor)
        if assignment == "mine":
            clauses.append("assignee.user_id = ?")
            params.append(actor)
        elif assignment == "unassigned":
            clauses.append("assignee.user_id IS NULL")
        for value, clause in (
            (state, "c.state = ?"),
            (service, "c.service = ?"),
            (reason, "c.reason = ?"),
            (since, "c.created_at >= ?"),
            (until, "c.created_at < ?"),
        ):
            if value is not None:
                clauses.append(clause)
                params.append(value)
        scope = (
            " WHERE " + " AND ".join(clauses) if clauses else " WHERE 1 = 1"
        )
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN")
            if before is not None:
                cursor = db.execute(
                    _CASE_SELECT + scope + " AND c.case_id = ?",
                    (*params, before),
                ).fetchone()
                if cursor is None:
                    raise _not_found()
                scope += " AND (c.created_at, c.case_id) < (?, ?)"
                params.extend((cursor["created_at"], cursor["case_id"]))
            rows = db.execute(
                _CASE_SELECT
                + scope
                + " ORDER BY c.created_at DESC, c.case_id DESC LIMIT ?",
                (*params, limit + 1),
            ).fetchall()
        items = [
            self._project(row, admin_id=actor if admin else None)
            for row in rows[:limit]
        ]
        return {
            "items": items,
            "next_before": items[-1]["case_id"] if len(rows) > limit else None,
        }

    def detail(self, actor: str, key: str, *, admin: bool) -> dict:
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN")
            row = self._row(db, key)
            if row is None or (not admin and row["owner_user_id"] != actor):
                raise _not_found()
            events = db.execute(
                """
                SELECT revision, action, actor_role, resolution, occurred_at
                FROM hub_support_case_events WHERE case_id = ? ORDER BY revision
                """,
                (key,),
            ).fetchall()
        return {
            **self._project(row, admin_id=actor if admin else None),
            "events": [dict(event) for event in events],
        }

    def receipt_pointer(
        self, actor: str, key: str, *, admin: bool
    ) -> tuple[str, str] | None:
        with connect_hub_database(self.database) as db:
            row = self._row(db, key)
        if row is None or (not admin and row["owner_user_id"] != actor):
            raise _not_found()
        return (
            (row["owner_user_id"], row["query_id"])
            if row["query_id"]
            else None
        )

    def update(
        self, actor: str, key: str, body: EmployeeCaseUpdate | AdminCaseUpdate
    ) -> dict:
        admin = isinstance(body, AdminCaseUpdate)
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN IMMEDIATE")
            current = self._row(db, key)
            if current is None or (
                not admin and current["owner_user_id"] != actor
            ):
                raise _not_found()
            if current["revision"] != body.revision:
                raise HTTPException(
                    409, "Support case changed. Reload the current details."
                )
            state, action = current["state"], body.action
            handler = current["assignee_user_id"]
            active_handler = current["assignee_username"] is not None
            assignee, resolution = None, None
            if (
                not admin
                and action == "withdraw"
                and state in ("open", "assigned")
            ):
                target = "withdrawn"
            elif not admin and action == "reopen" and state == "resolved":
                self._check_limit(db, actor)
                target = "open"
            elif (
                admin
                and action == "claim"
                and (
                    state == "open"
                    or (state == "assigned" and not active_handler)
                )
            ):
                target, assignee = "assigned", actor
            elif (
                admin
                and action == "release"
                and state == "assigned"
                and handler == actor
            ):
                target = "open"
            elif (
                admin
                and action == "resolve"
                and state == "assigned"
                and handler == actor
            ):
                target, assignee, resolution = (
                    "resolved",
                    actor,
                    body.resolution,
                )
            else:
                raise HTTPException(
                    409, "Support case action unavailable in the current state"
                )
            revision, now = body.revision + 1, utc_now()
            db.execute(
                """
                UPDATE hub_support_cases
                SET state = ?, assignee_user_id = ?, resolution = ?, revision = ?, updated_at = ?
                WHERE case_id = ?
                """,
                (target, assignee, resolution, revision, now, key),
            )
            self._event(
                db,
                key,
                revision,
                action,
                "admin" if admin else "employee",
                actor,
                resolution,
                now,
            )
            return self._project(
                self._row(db, key), admin_id=actor if admin else None
            )

    def report(self, days: int, observed: datetime) -> dict:
        first = observed.date() - timedelta(days=days - 1)
        daily = {
            (first + timedelta(days=i)).isoformat(): 0 for i in range(days)
        }
        by_state = dict.fromkeys(
            ("open", "assigned", "resolved", "withdrawn"), 0
        )
        by_service = dict.fromkeys(
            ("general", "knowledge", "jira", "oa", "gitlab"), 0
        )
        by_reason = dict.fromkeys(
            ("access", "unavailable", "incorrect_result", "other"), 0
        )
        attention = {
            "unassigned_active": 0,
            "active_at_least_24h": 0,
            "active_at_least_72h": 0,
        }
        elapsed_minutes = 0.0
        with connect_hub_database(self.database) as db:
            rows = db.execute(
                """
                SELECT substr(c.created_at, 1, 10) AS day, c.state, c.service, c.reason, COUNT(*) AS total,
                    SUM(CASE WHEN c.state IN ('open', 'assigned') AND active.user_id IS NULL
                        THEN 1 ELSE 0 END) AS unassigned_active,
                    SUM(CASE WHEN c.state IN ('open', 'assigned') AND c.created_at <= ?
                        THEN 1 ELSE 0 END) AS active_at_least_24h,
                    SUM(CASE WHEN c.state IN ('open', 'assigned') AND c.created_at <= ?
                        THEN 1 ELSE 0 END) AS active_at_least_72h,
                    SUM(CASE WHEN c.state = 'resolved'
                        THEN MAX(0, (julianday(c.updated_at) - julianday(c.created_at)) * 1440.0)
                        ELSE 0 END) AS elapsed_minutes
                FROM hub_support_cases AS c
                LEFT JOIN hub_users AS active ON active.user_id = c.assignee_user_id
                    AND active.role = 'admin' AND active.disabled = 0
                WHERE c.created_at >= ? AND c.created_at <= ?
                GROUP BY day, c.state, c.service, c.reason
                """,
                (
                    (observed - timedelta(hours=24)).isoformat(),
                    (observed - timedelta(hours=72)).isoformat(),
                    first.isoformat(),
                    observed.isoformat(),
                ),
            ).fetchall()
        for row in rows:
            total = row["total"]
            daily[row["day"]] += total
            by_state[row["state"]] += total
            by_service[row["service"]] += total
            by_reason[row["reason"]] += total
            for key in attention:
                attention[key] += row[key]
            elapsed_minutes += row["elapsed_minutes"]
        return {
            "from_date": first.isoformat(),
            "through_date": observed.date().isoformat(),
            "observed_at": observed.isoformat(),
            "total": sum(daily.values()),
            "by_state": by_state,
            "by_service": by_service,
            "by_reason": by_reason,
            "attention": attention,
            "mean_resolution_minutes": round(
                elapsed_minutes / by_state["resolved"]
            )
            if by_state["resolved"]
            else None,
            "days": [
                {"date": day, "total": count} for day, count in daily.items()
            ],
        }
