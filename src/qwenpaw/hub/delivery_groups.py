"""One conversation per delivery task, with attachments and a task bot."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import sqlite3
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from starlette.concurrency import run_in_threadpool

from .auth import HubUser
from .database import utc_now
from .delivery_store import DeliveryStore, _mentions, _stages, _team
from .delivery_subtasks import DeliverySubtasks
from .delivery_workflow import WorkMessage

MAX_FILE_BYTES = 2 * 1024 * 1024
_MAX_GROUP_FILE_BYTES = 20 * 1024 * 1024
_REPLY_KINDS = frozenset(
    {
        "discussion",
        "question",
        "feedback",
        "reply",
        "file",
        "bot",
        "bot_reminder",
        "subtask",
        "test_run",
    }
)
_BOT_PREFIXES = ("@任务机器人", "@task bot", "@taskbot")
_SPECIALIST_MENTIONS = {
    "@产品智能体": "product",
    "@product agent": "product",
    "@研发智能体": "engineering",
    "@engineering agent": "engineering",
    "@测试智能体": "qa",
    "@qa agent": "qa",
}
_BOT_COMMANDS = {
    "进度": "status",
    "status": "status",
    "progress": "status",
    "阻塞": "blocked",
    "blocked": "blocked",
    "报告": "report",
    "report": "report",
}
_logger = logging.getLogger(__name__)


def _file_fits(db: sqlite3.Connection, work: str, size: int) -> bool:
    used = db.execute(
        "SELECT COALESCE(SUM(length(content)), 0) FROM hub_delivery_group_files WHERE work_id = ?",
        (work,),
    ).fetchone()[0]
    return used + size <= _MAX_GROUP_FILE_BYTES


def _attach(
    db: sqlite3.Connection, work: str, sequence: int, name: str, content: bytes
) -> None:
    db.execute(
        "INSERT INTO hub_delivery_group_files(work_id, revision, filename, content) VALUES (?, ?, ?, ?)",
        (work, sequence, name, content),
    )


def _request_detail(
    db: sqlite3.Connection, work: str, actor: HubUser, key: str | None, fingerprint: str
) -> dict | None:
    if key is None:
        return {}
    previous = db.execute(
        "SELECT json_extract(detail_json, '$.request_hash') FROM hub_delivery_events "
        "WHERE work_id = ? AND actor_id = ? AND json_extract(detail_json, '$.request_id') = ?",
        (work, actor.user_id, key),
    ).fetchone()
    if previous is None:
        return {"request_id": key, "request_hash": fingerprint}
    if previous[0] != fingerprint:
        raise HTTPException(409, "This chat request ID has already been used")
    return None


def _bot_command(message: WorkMessage) -> str | None:
    text = message.text.casefold()
    prefix = next((value for value in _BOT_PREFIXES if text.startswith(value)), "")
    if not message.notify_bot and not prefix:
        return None
    intent = text[len(prefix) :].strip(" :：/?？。")
    direct = _BOT_COMMANDS.get(intent)
    if direct:
        return direct
    words = set(re.findall(r"[a-z]+", intent))
    for keyword, command in (
        ("报告", "report"),
        ("阻塞", "blocked"),
        ("进度", "status"),
    ):
        if keyword in intent or command in words:
            return command
    return "help"


def _addressed_specialists(body: WorkMessage) -> WorkMessage:
    if body.delegate or body.agents or body.request_id is None:
        return body
    remaining = body.text.casefold()
    roles = []
    while remaining:
        match = next(
            (
                handle
                for handle in _SPECIALIST_MENTIONS
                if remaining.startswith(handle)
                and remaining[len(handle) : len(handle) + 1]
                in (" ", "\n", "\t", ":", "：")
            ),
            None,
        )
        if match is None:
            break
        role = _SPECIALIST_MENTIONS[match]
        if role not in roles:
            roles.append(role)
        remaining = remaining[len(match) :].lstrip(" \t\n:：")
    return body.model_copy(update={"agents": roles}) if roles and remaining else body


class DeliveryGroups:
    def __init__(
        self, delivery: DeliveryStore, subtasks: DeliverySubtasks | None = None
    ):
        self.delivery = delivery
        self.subtasks = subtasks

    def require_access(self, project: str, work: str, actor: HubUser) -> None:
        with self.delivery._connect() as db:
            db.execute("BEGIN")
            self.delivery._require_roles(db, project, actor)
            self.delivery._work(db, project, work)

    def post(self, project: str, work: str, body: WorkMessage, actor: HubUser) -> None:
        # Old chat requests retain their fingerprint even when handling a text mention.
        payload = body.model_dump_json(
            exclude=None if body.delegate or body.agents else {"agents", "delegate"}
        )
        body = _addressed_specialists(body)
        with self.delivery._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            roles = self.delivery._require_roles(db, project, actor)
            item = self.delivery._work(db, project, work)
            if body.delegate and "leader" not in roles:
                raise HTTPException(403, "A project leader must delegate subtasks")
            invoking = body.delegate or bool(body.agents)
            if invoking and self.subtasks is None:
                raise HTTPException(503, "Delivery specialists are unavailable")
            fingerprint = hashlib.sha256(payload.encode()).hexdigest()
            detail = _request_detail(db, work, actor, body.request_id, fingerprint)
            if detail is None:
                return
            if body.reply_to is not None:
                parent = db.execute(
                    "SELECT kind FROM hub_delivery_events WHERE work_id = ? AND revision = ?",
                    (work, body.reply_to),
                ).fetchone()
                if parent is None or parent["kind"] not in _REPLY_KINDS:
                    raise HTTPException(404, "Group message unavailable")

            members = {
                person["user_id"]: person["username"]
                for person in _team(db, project)["members"]
                if person["roles"]
            }
            targets = list(dict.fromkeys(body.mentions))
            if any(user_id not in members for user_id in targets):
                raise HTTPException(422, "Mention a current member of this task group")
            mentions = [
                {"user_id": user_id, "username": members[user_id]}
                for user_id in targets
            ]
            command = _bot_command(body) if not invoking else None
            if mentions:
                detail["mentions"] = mentions
            if command is not None:
                detail["mentions_bot"] = True
            if invoking:
                detail["agents"] = self.subtasks.selected_roles(body)
                detail["delegated"] = body.delegate
            sequence = self.delivery._event(
                db,
                item,
                actor,
                body.kind,
                text=body.text,
                detail=detail,
                reply_to=body.reply_to,
            )
            _mentions(
                db,
                work,
                sequence,
                [user for user in mentions if user["user_id"] != actor.user_id],
            )
            if command is not None:
                self._reply(db, item, command, sequence, members)
            if invoking:
                self.subtasks.enqueue(db, item, body, actor, roles, sequence)

    def _reply(
        self,
        db: sqlite3.Connection,
        item: sqlite3.Row,
        command: str,
        reply_to: int,
        members: dict[str, str],
    ) -> None:
        work = item["work_id"]
        detail: dict = {"command": command}
        content = None
        if command != "help":
            stages = [
                {
                    "stage": row["stage_key"],
                    "state": row["state"],
                    "assignee": members.get(row["assignee_id"]),
                }
                for row in _stages(db, work).values()
            ]
            detail.update(
                total=len(stages),
                done=sum(stage["state"] == "done" for stage in stages),
                blocked=[
                    stage["stage"] for stage in stages if stage["state"] == "blocked"
                ],
            )
            counts = dict(
                db.execute(
                    "SELECT state, COUNT(*) FROM hub_delivery_subtasks WHERE work_id = ? GROUP BY state",
                    (work,),
                ).fetchall()
            )
            if counts:
                detail["subtask_counts"] = counts
            if command == "report":
                content = json.dumps(
                    {
                        "work_id": work,
                        "title": item["title"],
                        "generated_at": utc_now(),
                        "stages": stages,
                        "subtask_counts": counts,
                    },
                    ensure_ascii=False,
                    indent=2,
                ).encode()
                if not _file_fits(db, work, len(content)):
                    detail["command"] = "report_full"
                    content = None
        sequence = self.delivery._event(
            db, item, None, "bot", detail=detail, reply_to=reply_to
        )
        if content is not None:
            _attach(db, work, sequence, f"task-progress-{work[:8]}.json", content)

    def upload(
        self,
        project: str,
        work: str,
        actor: HubUser,
        name: str,
        content: bytes,
        request_id: str | None,
    ) -> None:
        if name in ("", ".", "..") or any(
            c in "/\\" or ord(c) < 32 or ord(c) == 127 for c in name
        ):
            raise HTTPException(
                422, "Use a file name without a directory or control characters"
            )
        if not content:
            raise HTTPException(422, "Choose a non-empty file")
        if len(content) > MAX_FILE_BYTES:
            raise HTTPException(413, "Task group files are limited to 2 MiB")
        with self.delivery._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self.delivery._require_roles(db, project, actor)
            item = self.delivery._work(db, project, work)
            fingerprint = hashlib.sha256(name.encode() + b"\0" + content).hexdigest()
            detail = _request_detail(db, work, actor, request_id, fingerprint)
            if detail is None:
                return
            if not _file_fits(db, work, len(content)):
                raise HTTPException(
                    413, "This task group has reached its 20 MiB file limit"
                )
            sequence = self.delivery._event(db, item, actor, "file", detail=detail)
            _attach(db, work, sequence, name, content)

    def download(
        self, project: str, work: str, sequence: int, actor: HubUser
    ) -> tuple[str, bytes]:
        with self.delivery._connect() as db:
            db.execute("BEGIN")
            self.delivery._require_roles(db, project, actor)
            self.delivery._work(db, project, work)
            row = db.execute(
                "SELECT filename, content FROM hub_delivery_group_files WHERE work_id = ? AND revision = ?",
                (work, sequence),
            ).fetchone()
            if row is None:
                raise HTTPException(404, "Group file unavailable")
            return row["filename"], row["content"]

    def mark_read(self, project: str, work: str, through: int, actor: HubUser) -> None:
        with self.delivery._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self.delivery._require_roles(db, project, actor)
            self.delivery._work(db, project, work)
            latest = db.execute(
                "SELECT MAX(revision) FROM hub_delivery_events WHERE work_id = ?",
                (work,),
            ).fetchone()[0]
            if latest is None or through > latest:
                raise HTTPException(
                    422, "The read cursor must refer to this task group's history"
                )
            db.execute(
                "INSERT INTO hub_delivery_group_reads(work_id, user_id, revision) VALUES (?, ?, ?) "
                "ON CONFLICT(work_id, user_id) DO UPDATE SET revision = excluded.revision "
                "WHERE excluded.revision > hub_delivery_group_reads.revision",
                (work, actor.user_id, through),
            )

    def remind_blocked(self, hours: int) -> None:
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
        with self.delivery._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            candidates = db.execute(
                "SELECT w.work_id, w.project_id, s.stage_key, s.assignee_id, s.role, e.revision AS block_revision "
                "FROM hub_delivery_stages AS s JOIN hub_delivery_work AS w USING(work_id) "
                "JOIN hub_enterprise_projects AS p USING(project_id) "
                "JOIN hub_delivery_events AS e ON e.work_id = s.work_id AND e.revision = ("
                "SELECT MAX(block.revision) FROM hub_delivery_events AS block "
                "WHERE block.work_id = s.work_id AND block.stage_key = s.stage_key AND block.kind = 'block') "
                "WHERE p.active = 1 AND p.connection_scope = ? AND s.state = 'blocked' AND e.created_at <= ? "
                "AND NOT EXISTS (SELECT 1 FROM hub_delivery_events AS reminder WHERE reminder.work_id = w.work_id "
                "AND reminder.kind = 'bot_reminder' AND json_extract(reminder.detail_json, '$.block_revision') = e.revision) "
                "ORDER BY e.created_at, w.work_id, s.position LIMIT 50",
                (self.delivery.projects.scope, cutoff),
            ).fetchall()
            for row in candidates:
                assignee = db.execute(
                    "SELECT u.user_id, u.username FROM hub_users AS u JOIN hub_delivery_roles AS r "
                    "ON r.owner_user_id = u.user_id WHERE r.project_id = ? AND r.role = ? "
                    "AND u.user_id = ? AND u.disabled = 0 AND u.deleted_at IS NULL",
                    (row["project_id"], row["role"], row["assignee_id"]),
                ).fetchone()
                mentions = [dict(assignee)] if assignee is not None else []
                sequence = self.delivery._event(
                    db,
                    row,
                    None,
                    "bot_reminder",
                    stage=row["stage_key"],
                    detail={
                        "block_revision": row["block_revision"],
                        "mentions": mentions,
                    },
                )
                _mentions(db, row["work_id"], sequence, mentions)

    async def watch(self, hours: int) -> None:
        while True:
            try:
                await run_in_threadpool(self.remind_blocked, hours)
            except sqlite3.Error:
                _logger.warning(
                    "Task group blocked-stage check could not run", exc_info=True
                )
            await asyncio.sleep(60)
