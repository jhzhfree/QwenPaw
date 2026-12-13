"""Encrypted project history and the evidence required to reopen it."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from ..enterprise_chat import MAX_ENTERPRISE_READS, TURN_TTL_SECONDS
from .auth import HubUser
from .database import connect_hub_database
from .enterprise_projects import ProjectStore, ProjectTurn
from .enterprise_reads import ReadOperation

PROJECT_HISTORY_CIPHER = "ENTERPRISE_PROJECT_HISTORY_CIPHER"
_HISTORY_LIMIT = 20
_SECONDS_PER_DAY = 86_400
_logger = logging.getLogger(__name__)

HISTORY_WITH_SCOPE = """
    SELECT h.*, s.project_id, s.owner_user_id, s.membership_epoch,
           s.policy_epoch, s.agent_id
    FROM hub_enterprise_project_history AS h
    JOIN hub_enterprise_project_sessions AS s USING (session_id)
"""


class ReadEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation: ReadOperation
    arguments: dict
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class HistoryContent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    question: str = Field(min_length=1, max_length=2048)
    answer: str | None = Field(default=None, min_length=1, max_length=8000)
    note_revision: int | None = Field(default=None, ge=0)
    reads: list[ReadEvidence] = Field(
        default_factory=list,
        max_length=MAX_ENTERPRISE_READS,
    )


class _SealedHistory(BaseModel):
    model_config = ConfigDict(extra="forbid")

    identity: tuple[str, str, str, str, str, str, str]
    content: HistoryContent


def _row_identity(row: sqlite3.Row) -> tuple[str, ...]:
    return tuple(
        row[key]
        for key in (
            "project_id",
            "owner_user_id",
            "membership_epoch",
            "policy_epoch",
            "session_id",
            "agent_id",
            "query_id",
        )
    )


def open_history(cipher: Fernet, row: sqlite3.Row) -> HistoryContent:
    """Authenticate a row and its ownership, session and permission versions."""
    sealed = _SealedHistory.model_validate_json(
        cipher.decrypt(row["encrypted_payload"])
    )
    if sealed.identity != _row_identity(row):
        raise ValueError("Project history scope does not match")
    content = sealed.content
    if bool(row["ready"]) != (content.answer is not None) or (
        row["ready"] and (content.note_revision is None or not content.reads)
    ):
        raise ValueError("Project history state does not match")
    return content


def _timestamp(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


def purge_expired_history(database: Path, days: int | None) -> None:
    """Enforce stored deadlines even when the history feature is switched off."""
    now = int(time.time())
    cutoff = now - days * _SECONDS_PER_DAY if days is not None else None
    expired = "expires_at <= ? OR (ready = 1 AND created_at <= ?)"
    with connect_hub_database(database) as db:
        if (
            db.execute(
                f"SELECT 1 FROM hub_enterprise_project_history WHERE {expired} LIMIT 1",
                (now, cutoff),
            ).fetchone()
            is not None
        ):
            db.execute(
                f"DELETE FROM hub_enterprise_project_history WHERE {expired}",
                (now, cutoff),
            )


async def watch_history_retention(database: Path, days: int | None) -> None:
    while True:
        try:
            await run_in_threadpool(purge_expired_history, database, days)
        except sqlite3.Error:
            _logger.warning("Project history retention cleanup could not run")
        await asyncio.sleep(15 * 60)


class ProjectHistoryStore:
    """Collect authenticated read evidence before atomically saving a reply."""

    def __init__(
        self, projects: ProjectStore, cipher: Fernet, retention_days: int
    ):
        self.projects = projects
        self.cipher = cipher
        self.retention_seconds = retention_days * _SECONDS_PER_DAY

    def _connect(self) -> sqlite3.Connection:
        return connect_hub_database(self.projects.database)

    def _seal(
        self, turn: ProjectTurn, query: str, content: HistoryContent
    ) -> bytes:
        identity = (
            *turn.grant.identity,
            turn.session_id,
            turn.agent_id,
            query,
        )
        return self.cipher.encrypt(
            _SealedHistory(
                identity=identity,
                content=content,
            )
            .model_dump_json()
            .encode()
        )

    def _row(
        self,
        db: sqlite3.Connection,
        turn: ProjectTurn,
        query: str,
        *,
        ready: bool,
    ) -> sqlite3.Row:
        now = int(time.time())
        row = db.execute(
            f"{HISTORY_WITH_SCOPE} WHERE h.session_id = ? AND h.query_id = ? "
            "AND h.ready = ? AND h.expires_at > ? AND h.created_at > ?",
            (
                turn.session_id,
                query,
                int(ready),
                now,
                now - self.retention_seconds,
            ),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "Project history entry unavailable")
        return row

    def _content(self, row: sqlite3.Row) -> HistoryContent:
        try:
            return open_history(self.cipher, row)
        except (InvalidToken, ValueError) as error:
            raise HTTPException(
                503, "Project history entry unavailable"
            ) from error

    def _staging(
        self,
        db: sqlite3.Connection,
        turn: ProjectTurn,
        query: str,
    ) -> HistoryContent:
        self.projects._assert_current(db, turn)
        return self._content(self._row(db, turn, query, ready=False))

    def _update(
        self,
        db: sqlite3.Connection,
        turn: ProjectTurn,
        query: str,
        content: HistoryContent,
    ) -> None:
        db.execute(
            "UPDATE hub_enterprise_project_history SET encrypted_payload = ? WHERE query_id = ?",
            (self._seal(turn, query, content), query),
        )

    def begin(self, turn: ProjectTurn, query: str, question: str) -> None:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self.projects._assert_current(db, turn)
            now = int(time.time())
            active = db.execute(
                "SELECT COUNT(*) FROM hub_enterprise_project_history WHERE session_id = ? "
                "AND ready = 0 AND expires_at > ?",
                (turn.session_id, now),
            ).fetchone()[0]
            if active >= 2:
                raise HTTPException(
                    429, "This project session has pending archived queries"
                )
            db.execute(
                "INSERT INTO hub_enterprise_project_history "
                "(query_id, session_id, ready, encrypted_payload, created_at, expires_at) "
                "VALUES (?, ?, 0, ?, ?, ?)",
                (
                    query,
                    turn.session_id,
                    self._seal(turn, query, HistoryContent(question=question)),
                    now,
                    now + TURN_TTL_SECONDS,
                ),
            )

    def context(self, turn: ProjectTurn, query: str) -> str:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            content = self._staging(db, turn, query)
            note = self.projects._note(db, turn)
            if content.note_revision is None:
                content.note_revision = note["revision"]
                self._update(db, turn, query, content)
            elif content.note_revision != note["revision"]:
                raise HTTPException(
                    409, "Project note changed during the query"
                )
            return note["text"]

    def capture(
        self, turn: ProjectTurn, query: str, evidence: ReadEvidence
    ) -> None:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            content = self._staging(db, turn, query)
            if (
                content.note_revision is None
                or len(content.reads) >= MAX_ENTERPRISE_READS
            ):
                raise HTTPException(
                    409, "Project query evidence is unavailable"
                )
            content.reads.append(evidence)
            self._update(db, turn, query, content)

    def finish(
        self, turn: ProjectTurn, query: str, answer: str, duration_ms: int
    ) -> None:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            content = self._staging(db, turn, query)
            if (
                not content.reads
                or self.projects._note(db, turn)["revision"]
                != content.note_revision
            ):
                raise HTTPException(
                    409, "Project query evidence is unavailable"
                )
            content.answer = answer
            now = int(time.time())
            db.execute(
                "UPDATE hub_enterprise_project_history SET ready = 1, encrypted_payload = ?, "
                "created_at = ?, expires_at = ? WHERE query_id = ?",
                (
                    self._seal(turn, query, content),
                    now,
                    now + self.retention_seconds,
                    query,
                ),
            )
            self.projects.record_receipt(db, turn, query, 200, duration_ms)
            db.execute(
                "DELETE FROM hub_enterprise_project_history WHERE sequence IN ("
                "SELECT sequence FROM hub_enterprise_project_history WHERE session_id = ? "
                "AND ready = 1 ORDER BY created_at DESC, sequence DESC LIMIT -1 OFFSET ?)",
                (turn.session_id, _HISTORY_LIMIT),
            )

    def abandon(self, query: str) -> None:
        with self._connect() as db:
            db.execute(
                "DELETE FROM hub_enterprise_project_history WHERE query_id = ? AND ready = 0",
                (query,),
            )

    def list(self, owner: str, project: str, session: str) -> list[dict]:
        now = int(time.time())
        with self._connect() as db:
            db.execute("BEGIN")
            self.projects._turn(db, owner, project, session)
            rows = db.execute(
                "SELECT query_id, created_at, expires_at FROM hub_enterprise_project_history "
                "WHERE session_id = ? AND ready = 1 AND expires_at > ? AND created_at > ? "
                "ORDER BY created_at DESC, sequence DESC",
                (session, now, now - self.retention_seconds),
            )
            return [
                {
                    "id": row["query_id"],
                    "created_at": _timestamp(row["created_at"]),
                    "expires_at": _timestamp(
                        min(
                            row["expires_at"],
                            row["created_at"] + self.retention_seconds,
                        )
                    ),
                }
                for row in rows
            ]

    def load(
        self,
        turn: ProjectTurn,
        query: str,
        *,
        reader: HubUser | None = None,
    ) -> HistoryContent:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE" if reader is not None else "BEGIN")
            self.projects._assert_current(db, turn)
            content = self._content(self._row(db, turn, query, ready=True))
            if (
                self.projects._note(db, turn)["revision"]
                != content.note_revision
            ):
                raise HTTPException(409, "Project history context has changed")
            if reader is not None:
                self.projects.operations.record(
                    actor_user_id=reader.user_id,
                    actor_username=reader.username,
                    action="enterprise.project.history.open",
                    resource_type="enterprise_project_history",
                    resource_id=query,
                    detail={"source_count": len(content.reads)},
                    connection=db,
                )
            return content

    def delete(
        self, owner: str, project: str, session: str, query: str
    ) -> None:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            turn = self.projects._turn(db, owner, project, session)
            row = self._row(db, turn, query, ready=True)
            db.execute(
                "DELETE FROM hub_enterprise_project_history WHERE sequence = ?",
                (row["sequence"],),
            )
