# -*- coding: utf-8 -*-
"""Durable notifications from committed support case events."""

from pathlib import Path
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .database import connect_hub_database, utc_now

Audience = Literal["employee", "admin"]
Number = Annotated[int, Field(ge=1, le=2**53 - 1)]
_SCOPE = "recipient_user_id = ? AND audience = ?"


class AcknowledgeNotices(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ids: list[Annotated[Number, Field(strict=True)]] = Field(
        min_length=1,
        max_length=50,
    )


def notify(
    db,
    recipient: str | None,
    audience: Audience,
    key: str,
    revision: int,
) -> None:
    if recipient is not None:
        db.execute(
            """
            INSERT INTO hub_support_notifications(recipient_user_id, audience, case_id, revision)
            VALUES (?, ?, ?, ?)
            """,
            (recipient, audience, key, revision),
        )


def _unread(db, parameters: tuple) -> int:
    return db.execute(
        f"SELECT COUNT(*) FROM hub_support_notifications WHERE {_SCOPE} AND read_at IS NULL",
        parameters,
    ).fetchone()[0]


class SupportInbox:
    def __init__(self, database: Path):
        self.database = database

    def listing(
        self,
        actor: str,
        audience: Audience,
        *,
        unread_only: bool,
        before: int | None,
        limit: int,
    ) -> dict:
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN")
            scope = (actor, audience)
            if (
                before is not None
                and db.execute(
                    f"SELECT 1 FROM hub_support_notifications WHERE {_SCOPE} AND notification_id = ?",
                    (*scope, before),
                ).fetchone()
                is None
            ):
                raise HTTPException(404, "Support notification unavailable")
            filters = " AND n.read_at IS NULL" if unread_only else ""
            parameters: list[object] = [*scope]
            if before is not None:
                filters += " AND n.notification_id < ?"
                parameters.append(before)
            rows = db.execute(
                f"""
                SELECT n.notification_id, n.case_id, n.revision, n.read_at, e.action, e.occurred_at
                FROM hub_support_notifications AS n
                JOIN hub_support_case_events AS e USING(case_id, revision)
                WHERE {_SCOPE}{filters}
                ORDER BY n.notification_id DESC LIMIT ?
                """,
                (*parameters, limit + 1),
            ).fetchall()
            return {
                "items": [dict(row) for row in rows[:limit]],
                "next_before": rows[limit - 1]["notification_id"]
                if len(rows) > limit
                else None,
                "unread": _unread(db, scope),
            }

    def acknowledge(
        self,
        actor: str,
        audience: Audience,
        ids: list[int],
    ) -> dict:
        identifiers = tuple(dict.fromkeys(ids))
        placeholders = ",".join("?" for _ in identifiers)
        scope = (actor, audience)
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN IMMEDIATE")
            where = f"{_SCOPE} AND notification_id IN ({placeholders})"
            if db.execute(
                f"SELECT COUNT(*) FROM hub_support_notifications WHERE {where}",
                (*scope, *identifiers),
            ).fetchone()[0] != len(identifiers):
                raise HTTPException(404, "Support notification unavailable")
            updated = db.execute(
                f"""
                UPDATE hub_support_notifications SET read_at = ?
                WHERE {where} AND read_at IS NULL
                """,
                (utc_now(), *scope, *identifiers),
            ).rowcount
            return {"updated": updated, "unread": _unread(db, scope)}
