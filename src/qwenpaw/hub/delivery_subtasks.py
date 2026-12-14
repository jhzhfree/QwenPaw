"""Durable role-based delegation and managed specialist execution."""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Annotated, Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import (
    BaseModel,
    ConfigDict,
    StringConstraints,
    ValidationError,
    model_validator,
)
from starlette.concurrency import run_in_threadpool

from .auth import HubUser
from .database import utc_now
from .delivery_authority import current_subtask_authority
from .delivery_store import DeliveryStore, _mentions, _roles, _stages, _team
from .delivery_workflow import WorkMessage
from .model_service.gateway import ModelGateway

if TYPE_CHECKING:
    from .delivery_execution import DeliveryExecutions

_ROLE_TASKS = {
    "product": "Turn the request into a brief with scope, non-goals, acceptance criteria and decisions for stakeholders.",
    "engineering": "Produce an implementation proposal with affected components, ordered steps, dependencies and verification. Mark assumptions and describe any handoff to QA.",
    "qa": "Produce a verification plan with concrete cases, fixtures, expected results, regression scope and exit criteria. Identify genuine missing prerequisites.",
}
_MODEL_TIMEOUT = 90
_LEASE_SECONDS = 150
_MAX_PENDING = 24
_logger = logging.getLogger(__name__)


class SpecialistOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state: Literal["delivered", "blocked"]
    summary: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=600)
    ]
    deliverable: (
        Annotated[
            str, StringConstraints(strip_whitespace=True, min_length=1, max_length=6000)
        ]
        | None
    ) = None

    @model_validator(mode="after")
    def require_delivery(self):
        if self.state == "delivered" and self.deliverable is None:
            raise ValueError("A delivered subtask must include its work product")
        return self


class DeliverySubtasks:
    def __init__(self, delivery: DeliveryStore, gateway: ModelGateway, model_id: str):
        self.delivery = delivery
        self.gateway = gateway
        self.model_id = model_id
        self.executions: DeliveryExecutions | None = None

    @staticmethod
    def selected_roles(body: WorkMessage) -> list[str]:
        selected = set(body.agents)
        return [role for role in _ROLE_TASKS if not selected or role in selected]

    def enqueue(
        self,
        db,
        item,
        body: WorkMessage,
        actor: HubUser,
        roles: dict[str, str],
        sequence: int,
    ) -> list[str]:
        work = item["work_id"]
        project = item["project_id"]
        selected = self.selected_roles(body)
        pending = db.execute(
            "SELECT COUNT(*) FROM hub_delivery_subtasks WHERE work_id = ? AND state IN ('queued','running')",
            (work,),
        ).fetchone()[0]
        if pending + len(selected) > _MAX_PENDING:
            raise HTTPException(
                409, "This task has reached its pending specialist limit"
            )
        grant = self.delivery.projects._visible(db, actor.user_id, project)
        grants = [roles["leader"]] if body.delegate else list(roles.values())
        member_roles = sorted(
            _team(db, project)["members"], key=lambda member: len(member["roles"])
        )
        stages = list(_stages(db, work).values())
        predecessor = None
        submitted = []
        for role in selected:
            eligible = [
                member["user_id"] for member in member_roles if role in member["roles"]
            ]
            owner = next(
                (
                    stage["assignee_id"]
                    for stage in stages
                    if stage["role"] == role and stage["assignee_id"] in eligible
                ),
                eligible[0] if eligible else None,
            )
            now = utc_now()
            job = db.execute(
                "INSERT INTO hub_delivery_subtasks(subtask_id, work_id, source_revision, depends_on, role, "
                "instruction, assignee_id, requested_by, membership_epoch, policy_epoch, token_version, grants_json, "
                "model_id, state, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?) "
                "RETURNING *",
                (
                    uuid4().hex,
                    work,
                    sequence,
                    predecessor,
                    role,
                    body.text,
                    owner,
                    actor.user_id,
                    grant["membership_epoch"],
                    grant["policy_epoch"],
                    actor.token_version,
                    json.dumps(grants),
                    self.model_id,
                    now,
                    now,
                ),
            ).fetchone()
            self._record(db, job, project)
            submitted.append(job["subtask_id"])
            predecessor = job["subtask_id"] if body.delegate else None
        return submitted

    @staticmethod
    def _public(job) -> dict:
        return {
            key: job[key]
            for key in (
                "subtask_id",
                "role",
                "assignee_id",
                "source_revision",
                "depends_on",
                "state",
                "reason",
                "updated_at",
            )
        }

    def list(self, project: str, work: str, actor: HubUser) -> dict:
        with self.delivery._connect() as db:
            db.execute("BEGIN")
            self.delivery._require_roles(db, project, actor)
            self.delivery._work(db, project, work)
            tasks = db.execute(
                "SELECT * FROM hub_delivery_subtasks WHERE work_id = ? "
                "ORDER BY created_at DESC, subtask_id DESC LIMIT 50",
                (work,),
            ).fetchall()
            return {"items": [self._public(task) for task in tasks]}

    def _record(self, db, job, project, result: SpecialistOutput | None = None) -> None:
        detail = {"subtask": self._public(job)}
        if result is not None:
            detail["deliverable"] = result.deliverable
        targets = []
        if job["state"] == "queued" and job["assignee_id"] != job["requested_by"]:
            assignee = job["assignee_id"]
            if assignee and job["role"] in _roles(db, project, assignee):
                name = db.execute(
                    "SELECT username FROM hub_users WHERE user_id = ?", (assignee,)
                ).fetchone()[0]
                targets.append({"user_id": assignee, "username": name})
        if targets:
            detail["mentions"] = targets
        sequence = self.delivery._event(
            db,
            job,
            None,
            "subtask",
            text=result.summary if result else None,
            detail=detail,
            reply_to=job["source_revision"],
        )
        _mentions(db, job["work_id"], sequence, targets)

    def _settle(self, db, job, project, result=None, reason=None):
        row = db.execute(
            "UPDATE hub_delivery_subtasks SET state = ?, reason = ?, result_json = ?, "
            "claim_id = NULL, lease_until = NULL, updated_at = ? WHERE subtask_id = ? RETURNING *",
            (
                result.state if result is not None else "blocked",
                reason,
                result.model_dump_json() if result is not None else None,
                utc_now(),
                job["subtask_id"],
            ),
        ).fetchone()
        self._record(db, row, project, result)
        if reason is not None and self.executions is not None:
            self.executions.preparation_blocked(db, row, reason)

    def claim(self) -> dict | None:
        # The write transaction makes claim and the in-group running receipt atomic.
        with self.delivery._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            base = (
                "FROM hub_delivery_subtasks AS s JOIN hub_delivery_work AS w USING(work_id) "
                "JOIN hub_enterprise_projects AS p ON p.project_id = w.project_id "
                "LEFT JOIN hub_delivery_subtasks AS previous ON previous.subtask_id = s.depends_on "
                "WHERE p.active = 1 AND p.connection_scope = ? "
            )
            scope = self.delivery.projects.scope
            stale = db.execute(
                "SELECT s.*, w.project_id "
                + base
                + "AND ((s.state = 'running' AND s.lease_until <= ?) OR (s.state = 'queued' AND previous.state = 'blocked')) "
                "ORDER BY s.created_at LIMIT 24",
                (scope, utc_now()),
            ).fetchall()
            for item in stale:
                self._settle(
                    db,
                    item,
                    item["project_id"],
                    reason="interrupted"
                    if item["state"] == "running"
                    else "dependency",
                )
            ready = db.execute(
                "SELECT s.*, w.project_id, w.title, w.brief, previous.result_json AS prior_result "
                + base
                + "AND s.state = 'queued' AND (s.depends_on IS NULL OR previous.state = 'delivered') "
                "ORDER BY s.created_at, s.subtask_id LIMIT 1",
                (scope,),
            ).fetchone()
            if ready is None:
                return None
            if ready["model_id"] != self.model_id or not current_subtask_authority(
                db, ready
            ):
                self._settle(db, ready, ready["project_id"], reason="access_changed")
                return None
            claim = uuid4().hex
            deadline = (
                datetime.now(timezone.utc) + timedelta(seconds=_LEASE_SECONDS)
            ).isoformat()
            row = db.execute(
                "UPDATE hub_delivery_subtasks SET state = 'running', claim_id = ?, lease_until = ?, updated_at = ? "
                "WHERE subtask_id = ? RETURNING *",
                (claim, deadline, utc_now(), ready["subtask_id"]),
            ).fetchone()
            self._record(db, row, ready["project_id"])
            return {**dict(ready), **dict(row)}

    def finish(
        self, task: dict, result: SpecialistOutput | None, reason: str | None
    ) -> None:
        with self.delivery._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute(
                "SELECT * FROM hub_delivery_subtasks WHERE subtask_id = ? AND claim_id = ? AND state = 'running'",
                (task["subtask_id"], task["claim_id"]),
            ).fetchone()
            if current is None:
                return
            if not current_subtask_authority(db, current):
                result, reason = None, "access_changed"
            elif current["lease_until"] <= utc_now():
                result, reason = None, "interrupted"
            if result is not None and not (
                self.executions is not None
                and self.executions.is_verification(db, current)
            ):
                try:
                    self.gateway.catalog.resolve(
                        task["requested_by"], task["model_id"], db
                    )
                except PermissionError:
                    result, reason = None, "model_unavailable"
            self._settle(db, current, task["project_id"], result, reason)

    async def _run(self, task: dict) -> None:
        result = None
        reason = None
        try:
            user = await run_in_threadpool(
                self.delivery.auth.current_workload_user, task["requested_by"]
            )
            if user is None or user.token_version != task["token_version"]:
                reason = "access_changed"
            else:
                async with asyncio.timeout(_MODEL_TIMEOUT):
                    execution = (
                        await run_in_threadpool(self.executions.get, task["subtask_id"])
                        if self.executions is not None
                        else None
                    )
                    if execution is not None:
                        result = await self.executions.prepare(task, execution)
                    else:
                        result = await self._ask(task)
                user = await run_in_threadpool(
                    self.delivery.auth.current_workload_user, task["requested_by"]
                )
                if user is None or user.token_version != task["token_version"]:
                    result, reason = None, "access_changed"
        except TimeoutError:
            reason = "timeout"
        except HTTPException as error:
            reason = (
                "model_unavailable"
                if error.status_code in (401, 403)
                else "model_error"
            )
        except (
            ValidationError,
            ValueError,
            KeyError,
            IndexError,
            AttributeError,
            TypeError,
        ):
            reason = "invalid_result"
        except Exception as error:
            _logger.warning("Delivery specialist failed (%s)", type(error).__name__)
            reason = "model_error"
        await run_in_threadpool(
            self.finish, task, result if reason is None else None, reason
        )

    async def _ask(self, task: dict) -> SpecialistOutput:
        instructions = (
            "You are the project delivery specialist for this role. "
            + _ROLE_TASKS[task["role"]]
            + " Work only with the supplied task context and use the requester's language. "
            "Provide a reviewable draft or explain the concrete blocker. Never claim to have used tools, written code to a repository, "
            "run tests or made a deployment. Return only a JSON object with state (delivered or blocked), a brief summary, "
            "and deliverable (plain text, required for delivered, at most 6000 characters)."
        )
        context = {
            "task": task["title"],
            "brief": task["brief"],
            "request": task["instruction"],
            "prior_stage_draft": json.loads(task["prior_result"])
            if task["prior_result"]
            else None,
        }
        return SpecialistOutput.model_validate_json(
            await self.model_text(task, instructions, context),
        )

    async def model_text(self, task: dict, instructions: str, context: dict) -> str:
        response = await self.gateway.call(
            {
                "user_id": task["requested_by"],
                "runtime_id": task["subtask_id"],
                "delivery_subtask_id": task["subtask_id"],
                "delivery_claim": task["claim_id"],
            },
            {
                "model": task["model_id"],
                "stream": False,
                "max_tokens": 2000,
                "messages": [
                    {"role": "system", "content": instructions},
                    {
                        "role": "user",
                        "content": json.dumps(context, ensure_ascii=False),
                    },
                ],
            },
            session_id=task["work_id"],
        )
        if response.status_code != 200:
            raise HTTPException(response.status_code)
        text = json.loads(response.body)["choices"][0]["message"]["content"].strip()
        if text.startswith("```") and text.endswith("```"):
            text = text.partition("\n")[2][:-3].strip()
        return text

    async def watch(self) -> None:
        while True:
            try:
                task = await run_in_threadpool(self.claim)
                if task is not None:
                    await self._run(task)
                    continue
            except sqlite3.Error:
                _logger.warning(
                    "Delivery specialist queue is temporarily unavailable",
                    exc_info=True,
                )
            await asyncio.sleep(1)
