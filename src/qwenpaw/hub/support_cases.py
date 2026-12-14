# -*- coding: utf-8 -*-
"""Employee-owned enterprise support cases and their transactionally ordered events."""

from __future__ import annotations

import builtins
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
from .support_inbox import notify

CaseService = Literal["general", "knowledge", "jira", "oa", "gitlab"]
CaseReason = Literal["access", "unavailable", "incorrect_result", "other"]
CaseState = Literal["open", "assigned", "resolved", "withdrawn"]
CaseResolution = Literal["restored", "policy_explained", "duplicate", "closed"]
CaseAssignment = Literal["mine", "unassigned"]
CaseOrder = Literal["newest", "oldest_reply"]
FollowupPrompt = Literal["confirm_restored", "retry_query", "check_access"]
FollowupAnswer = Literal["confirmed", "still_affected", "unable_to_check"]
_CASE_LIMIT = 20
_REMINDER_LIMIT = 3
_REMINDER_INTERVAL = timedelta(hours=24)

_REMINDER_AVAILABLE = """
    c.state = 'assigned' AND pending.request_revision IS NOT NULL
    AND assignee.user_id IS NOT NULL AND owner.disabled = 0 AND owner.deleted_at IS NULL
    AND owner.user_id != assignee.user_id
"""
_REMINDER_READY = f"""
    ({_REMINDER_AVAILABLE}) AND coalesce(reminder.sent_count, 0) < {_REMINDER_LIMIT}
    AND coalesce(reminder.last_sent_at, pending.requested_at) <= ?
"""

_CASE_SELECT = f"""
    SELECT c.*, owner.username AS owner_username, assignee.username AS assignee_username,
           pending.request_revision IS NOT NULL AS needs_reply,
           pending.requested_at AS reply_requested_at, pending.request_revision,
           coalesce(reminder.sent_count, 0) AS reminder_count, reminder.last_sent_at,
           ({_REMINDER_AVAILABLE}) AS reminder_available
    FROM hub_support_cases AS c
    JOIN hub_users AS owner ON owner.user_id = c.owner_user_id
    LEFT JOIN hub_users AS assignee
      ON assignee.user_id = c.assignee_user_id AND assignee.role = 'admin' AND assignee.disabled = 0
         AND assignee.deleted_at IS NULL
    LEFT JOIN hub_support_followups AS pending
      ON pending.case_id = c.case_id AND pending.reply_revision IS NULL AND pending.closed_revision IS NULL
    LEFT JOIN hub_support_reminders AS reminder
      ON reminder.case_id = pending.case_id AND reminder.request_revision = pending.request_revision
"""
_ACTIVE_ADMIN = "role = 'admin' AND disabled = 0 AND deleted_at IS NULL"


class NewSupportCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: UUID4
    service: CaseService
    reason: CaseReason
    query_id: Annotated[
        str,
        StringConstraints(pattern=QUERY_ID_PATTERN),
    ] | None = None


class EmployeeCaseUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["withdraw", "reopen", "answer_followup"]
    revision: int = Field(ge=1, strict=True)
    answer: FollowupAnswer | None = None

    @model_validator(mode="after")
    def validate_answer(self) -> EmployeeCaseUpdate:
        if (self.action == "answer_followup") != (self.answer is not None):
            raise ValueError(
                "An answer is required only when replying to a follow-up",
            )
        return self


class AdminCaseUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal[
        "claim",
        "release",
        "resolve",
        "handoff",
        "request_followup",
        "cancel_followup",
    ]
    revision: int = Field(ge=1, strict=True)
    resolution: CaseResolution | None = None
    assignee_id: Annotated[
        str,
        StringConstraints(pattern=QUERY_ID_PATTERN),
    ] | None = None
    prompt: FollowupPrompt | None = None

    @model_validator(mode="after")
    def validate_action_fields(self) -> AdminCaseUpdate:
        for action, field in (
            ("resolve", "resolution"),
            ("handoff", "assignee_id"),
            ("request_followup", "prompt"),
        ):
            if (self.action == action) != (getattr(self, field) is not None):
                raise ValueError(f"{field} is required only for {action}")
        return self


class ReminderItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: UUID4
    revision: int = Field(ge=1, strict=True)


class ReminderBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[ReminderItem] = Field(min_length=1, max_length=10)

    @model_validator(mode="after")
    def distinct_cases(self) -> ReminderBatch:
        if len({item.case_id for item in self.items}) != len(self.items):
            raise ValueError("Each case must appear once per reminder batch")
        return self


def _reminder_status(row, observed: datetime) -> dict:
    count, last = row["reminder_count"], row["last_sent_at"]
    next_at = None
    if not row["reminder_available"]:
        status = "unavailable"
    elif count >= _REMINDER_LIMIT:
        status = "limit"
    else:
        ready_at = (
            datetime.fromisoformat(last or row["reply_requested_at"])
            + _REMINDER_INTERVAL
        )
        status = "ready" if ready_at <= observed else "waiting"
        next_at = ready_at.isoformat()
    return {
        "status": status,
        "sent": count,
        "last_sent_at": last,
        "next_at": next_at,
    }


def _not_found() -> HTTPException:
    return HTTPException(404, "Support case unavailable")


class SupportCaseStore:
    def __init__(self, database: Path):
        self.database = database

    @staticmethod
    def _row(db, key: str):
        return db.execute(
            _CASE_SELECT + " WHERE c.case_id = ?",
            (key,),
        ).fetchone()

    @staticmethod
    def _project(
        row,
        *,
        admin_id: str | None = None,
        observed: datetime | None = None,
    ) -> dict:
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
                "reply_requested_at",
            )
        }
        result["needs_reply"] = bool(row["needs_reply"])
        if admin_id is not None:
            result["owner_username"] = row["owner_username"]
            result["assignee_username"] = row["assignee_username"]
            result["assigned_to_me"] = (
                row["assignee_username"] is not None
                and row["assignee_user_id"] == admin_id
            )
            if row["needs_reply"]:
                result["reminder"] = _reminder_status(
                    row,
                    observed or datetime.fromisoformat(utc_now()),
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
                        409,
                        "Support case identifier is already in use",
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
        needs_reply: bool | None = None,
        order: CaseOrder = "newest",
        min_reply_hours: int | None = None,
        reminder_ready: bool | None = None,
    ) -> dict:
        clauses: list[str] = []
        params: list[object] = []
        observed = datetime.fromisoformat(utc_now())
        if not admin:
            clauses.append("c.owner_user_id = ?")
            params.append(actor)
        if assignment == "mine":
            clauses.append("assignee.user_id = ?")
            params.append(actor)
        elif assignment == "unassigned":
            clauses.append("assignee.user_id IS NULL")
        if order == "oldest_reply" or min_reply_hours is not None:
            clauses.append("pending.requested_at IS NOT NULL")
        if min_reply_hours is not None:
            clauses.append("pending.requested_at <= ?")
            cutoff = observed - timedelta(hours=min_reply_hours)
            params.append(cutoff.isoformat())
        if admin and reminder_ready:
            clauses.append(_REMINDER_READY)
            params.append((observed - _REMINDER_INTERVAL).isoformat())
        for value, clause in (
            (state, "c.state = ?"),
            (service, "c.service = ?"),
            (reason, "c.reason = ?"),
            (since, "c.created_at >= ?"),
            (until, "c.created_at < ?"),
            (needs_reply, "(pending.request_revision IS NOT NULL) = ?"),
        ):
            if value is not None:
                clauses.append(clause)
                params.append(value)
        scope = (
            " WHERE " + " AND ".join(clauses) if clauses else " WHERE 1 = 1"
        )
        if order == "oldest_reply":
            timestamp_column, timestamp_key = (
                "pending.requested_at",
                "reply_requested_at",
            )
            direction, comparison = "ASC", ">"
        else:
            timestamp_column, timestamp_key = "c.created_at", "created_at"
            direction, comparison = "DESC", "<"
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN")
            if before is not None:
                cursor = db.execute(
                    _CASE_SELECT + scope + " AND c.case_id = ?",
                    (*params, before),
                ).fetchone()
                if cursor is None:
                    raise _not_found()
                scope += (
                    f" AND ({timestamp_column}, c.case_id) {comparison} (?, ?)"
                )
                params.extend((cursor[timestamp_key], cursor["case_id"]))
            rows = db.execute(
                _CASE_SELECT
                + scope
                + f" ORDER BY {timestamp_column} {direction}, c.case_id {direction} LIMIT ?",
                (*params, limit + 1),
            ).fetchall()
        items = [
            self._project(
                row,
                admin_id=actor if admin else None,
                observed=observed,
            )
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
                SELECT e.revision, e.action, e.actor_role, e.resolution, e.occurred_at,
                    asked.prompt, replied.answer
                FROM hub_support_case_events AS e
                LEFT JOIN hub_support_followups AS asked
                    ON asked.case_id = e.case_id AND asked.request_revision = e.revision
                LEFT JOIN hub_support_followups AS replied
                    ON replied.case_id = e.case_id AND replied.reply_revision = e.revision
                WHERE e.case_id = ? ORDER BY e.revision
                """,
                (key,),
            ).fetchall()
            followup = db.execute(
                """
                SELECT request_revision, prompt, requested_at, answer,
                    CASE WHEN reply_revision IS NOT NULL THEN 'answered'
                         WHEN closed_revision IS NOT NULL THEN 'closed' ELSE 'pending' END AS status
                FROM hub_support_followups WHERE case_id = ? ORDER BY request_revision DESC LIMIT 1
                """,
                (key,),
            ).fetchone()
        return {
            **self._project(row, admin_id=actor if admin else None),
            "events": [
                {
                    name: value
                    for name, value in dict(event).items()
                    if name not in ("prompt", "answer") or value is not None
                }
                for event in events
            ],
            "followup": dict(followup) if followup else None,
        }

    def assignees(self, actor: str, query: str) -> builtins.list[dict]:
        with connect_hub_database(self.database) as db:
            rows = db.execute(
                f"""
                SELECT user_id, username FROM hub_users
                WHERE {_ACTIVE_ADMIN} AND user_id != ? AND instr(lower(username), lower(?)) > 0
                ORDER BY username, user_id LIMIT 20
                """,
                (actor, query.strip()),
            ).fetchall()
        return [dict(row) for row in rows]

    def receipt_pointer(
        self,
        actor: str,
        key: str,
        *,
        admin: bool,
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

    def send_reminders(self, actor: str, batch: ReminderBatch) -> dict:
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN IMMEDIATE")
            if (
                db.execute(
                    f"SELECT 1 FROM hub_users WHERE user_id = ? AND {_ACTIVE_ADMIN}",
                    (actor,),
                ).fetchone()
                is None
            ):
                raise HTTPException(403, "Administrator permission required")
            now = utc_now()
            observed = datetime.fromisoformat(now)
            cases = []
            for item in batch.items:
                case = self._row(db, str(item.case_id))
                if (
                    case is None
                    or case["assignee_user_id"] != actor
                    or case["revision"] != item.revision
                    or _reminder_status(case, observed)["status"] != "ready"
                ):
                    raise HTTPException(
                        409,
                        "One or more cases cannot be reminded. Reload the queue.",
                    )
                cases.append(case)
            for case in cases:
                key, revision = case["case_id"], case["revision"] + 1
                db.execute(
                    "UPDATE hub_support_cases SET revision = ?, updated_at = ? WHERE case_id = ?",
                    (revision, now, key),
                )
                db.execute(
                    """
                    INSERT INTO hub_support_reminders(case_id, request_revision, sent_count, last_sent_at)
                    VALUES (?, ?, 1, ?)
                    ON CONFLICT(case_id, request_revision) DO UPDATE SET
                        sent_count = sent_count + 1, last_sent_at = excluded.last_sent_at
                    """,
                    (key, case["request_revision"], now),
                )
                self._event(
                    db,
                    key,
                    revision,
                    "remind_followup",
                    "admin",
                    actor,
                    None,
                    now,
                )
                notify(db, case["owner_user_id"], "employee", key, revision)
        return {"sent": len(cases)}

    def update(
        self,
        actor: str,
        key: str,
        body: EmployeeCaseUpdate | AdminCaseUpdate,
    ) -> dict:
        admin = isinstance(body, AdminCaseUpdate)
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN IMMEDIATE")
            current = self._row(db, key)
            if current is None or (
                not admin and current["owner_user_id"] != actor
            ):
                raise _not_found()
            if (
                admin
                and db.execute(
                    f"SELECT 1 FROM hub_users WHERE user_id = ? AND {_ACTIVE_ADMIN}",
                    (actor,),
                ).fetchone()
                is None
            ):
                raise HTTPException(403, "Administrator permission required")
            if current["revision"] != body.revision:
                raise HTTPException(
                    409,
                    "Support case changed. Reload the current details.",
                )
            state, action = current["state"], body.action
            handler = current["assignee_user_id"]
            active_handler = current["assignee_username"] is not None
            handled_by_actor = (
                state == "assigned" and active_handler and handler == actor
            )
            pending = current["needs_reply"]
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
            elif admin and action == "release" and handled_by_actor:
                target = "open"
            elif (
                isinstance(body, AdminCaseUpdate)
                and action == "resolve"
                and handled_by_actor
            ):
                target, assignee, resolution = (
                    "resolved",
                    actor,
                    body.resolution,
                )
            elif (
                isinstance(body, AdminCaseUpdate)
                and action == "handoff"
                and handled_by_actor
            ):
                assignee = body.assignee_id
                if (
                    assignee == actor
                    or db.execute(
                        f"SELECT 1 FROM hub_users WHERE user_id = ? AND {_ACTIVE_ADMIN}",
                        (assignee,),
                    ).fetchone()
                    is None
                ):
                    raise HTTPException(
                        422,
                        "Choose another active administrator",
                    )
                target = "assigned"
            elif (
                admin
                and action == "request_followup"
                and handled_by_actor
                and not pending
            ):
                target, assignee = "assigned", actor
            elif (
                admin
                and action == "cancel_followup"
                and handled_by_actor
                and pending
            ):
                target, assignee = "assigned", actor
            elif (
                not admin
                and action == "answer_followup"
                and state == "assigned"
                and pending
            ):
                target, assignee = "assigned", handler
            else:
                raise HTTPException(
                    409,
                    "Support case action unavailable in the current state",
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
            if (
                isinstance(body, AdminCaseUpdate)
                and action == "request_followup"
            ):
                db.execute(
                    """
                    INSERT INTO hub_support_followups(case_id, request_revision, prompt, requested_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (key, revision, body.prompt, now),
                )
            elif (
                isinstance(body, EmployeeCaseUpdate)
                and action == "answer_followup"
            ):
                db.execute(
                    """
                    UPDATE hub_support_followups SET reply_revision = ?, answer = ?
                    WHERE case_id = ? AND reply_revision IS NULL AND closed_revision IS NULL
                    """,
                    (revision, body.answer, key),
                )
            elif pending and action in (
                "release",
                "resolve",
                "withdraw",
                "cancel_followup",
            ):
                db.execute(
                    """
                    UPDATE hub_support_followups SET closed_revision = ?
                    WHERE case_id = ? AND reply_revision IS NULL AND closed_revision IS NULL
                    """,
                    (revision, key),
                )
            owner = current["owner_user_id"]
            if admin and owner != actor:
                notify(db, owner, "employee", key, revision)
            if action == "handoff":
                notify(db, assignee, "admin", key, revision)
            elif (
                action in ("answer_followup", "withdraw")
                and active_handler
                and handler != actor
            ):
                notify(db, handler, "admin", key, revision)
            return self._project(
                self._row(db, key),
                admin_id=actor if admin else None,
            )

    def report(self, days: int, observed: datetime) -> dict:
        first = observed.date() - timedelta(days=days - 1)
        daily = {
            (first + timedelta(days=i)).isoformat(): 0 for i in range(days)
        }
        by_state = dict.fromkeys(
            ("open", "assigned", "resolved", "withdrawn"),
            0,
        )
        by_service = dict.fromkeys(
            ("general", "knowledge", "jira", "oa", "gitlab"),
            0,
        )
        by_reason = dict.fromkeys(
            ("access", "unavailable", "incorrect_result", "other"),
            0,
        )
        attention = {
            "unassigned_active": 0,
            "active_at_least_24h": 0,
            "active_at_least_72h": 0,
        }
        elapsed_minutes = 0.0
        period = (first.isoformat(), observed.isoformat())
        cutoffs = tuple(
            (observed - timedelta(hours=hours)).isoformat()
            for hours in (24, 72)
        )
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN")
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
                    AND active.role = 'admin' AND active.disabled = 0 AND active.deleted_at IS NULL
                WHERE c.created_at >= ? AND c.created_at <= ?
                GROUP BY day, c.state, c.service, c.reason
                """,
                (*cutoffs, *period),
            ).fetchall()
            workflow = dict(
                db.execute(
                    """
                WITH cohort AS (
                    SELECT case_id FROM hub_support_cases WHERE created_at >= ? AND created_at <= ?
                )
                SELECT COUNT(*) AS requested, COUNT(f.reply_revision) AS answered,
                    COUNT(f.closed_revision) AS closed,
                    COUNT(*) - COUNT(f.reply_revision) - COUNT(f.closed_revision) AS pending,
                    COUNT(CASE WHEN f.reply_revision IS NULL AND f.closed_revision IS NULL
                        AND f.requested_at <= ? THEN 1 END) AS at_least_24h,
                    COUNT(CASE WHEN f.reply_revision IS NULL AND f.closed_revision IS NULL
                        AND f.requested_at <= ? THEN 1 END) AS at_least_72h,
                    ROUND(AVG((julianday(reply.occurred_at) - julianday(f.requested_at)) * 1440)) AS mean_reply_minutes,
                    (SELECT COUNT(*) FROM cohort JOIN hub_support_case_events USING(case_id)
                     WHERE action = 'handoff') AS handoffs
                FROM cohort JOIN hub_support_followups AS f USING(case_id)
                LEFT JOIN hub_support_case_events AS reply
                    ON reply.case_id = f.case_id AND reply.revision = f.reply_revision
                """,
                    (*period, *cutoffs),
                ).fetchone(),
            )
            reminders = dict(
                db.execute(
                    f"""
                WITH cohort AS ({_CASE_SELECT} WHERE c.created_at >= ? AND c.created_at <= ?)
                SELECT (SELECT COUNT(*) FROM cohort JOIN hub_support_case_events USING(case_id)
                        WHERE action = 'remind_followup') AS sent,
                    COUNT(CASE WHEN reminder_available AND reminder_count < {_REMINDER_LIMIT}
                        AND coalesce(last_sent_at, reply_requested_at) <= ? THEN 1 END) AS ready,
                    COUNT(CASE WHEN reminder_available AND reminder_count >= {_REMINDER_LIMIT}
                        THEN 1 END) AS at_limit
                FROM cohort
                """,
                    (*period, (observed - _REMINDER_INTERVAL).isoformat()),
                ).fetchone(),
            )
        reply_backlog = {
            name: workflow.pop(name)
            for name in ("at_least_24h", "at_least_72h")
        }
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
            "workflow": workflow,
            "reply_backlog": reply_backlog,
            "reminders": reminders,
            "mean_resolution_minutes": round(
                elapsed_minutes / by_state["resolved"],
            )
            if by_state["resolved"]
            else None,
            "days": [
                {"date": day, "total": count} for day, count in daily.items()
            ],
        }
