# -*- coding: utf-8 -*-
"""Private saved filters for the employee and administrator support queues."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Literal

from fastapi import HTTPException

from .database import connect_hub_database, utc_now

Scope = Literal["employee", "admin"]
_LIMIT = 12
_VIEW = "view_id, name, filters_json, revision, created_at, updated_at"
_OWNER = "owner_user_id = ? AND scope = ?"
_KEY = _OWNER + " AND view_id = ?"


def _public(row: sqlite3.Row) -> dict:
    view = dict(row)
    view["filters"] = json.loads(view.pop("filters_json"))
    return view


def _check_revision(row: sqlite3.Row | None, revision: int) -> None:
    if row is None:
        raise HTTPException(404, "Saved support view unavailable")
    if row["revision"] != revision:
        raise HTTPException(
            409,
            "Saved support view changed. Reload views and retry.",
        )


class SupportViewStore:
    def __init__(self, database: Path):
        self.database = database

    def list(self, owner: str, scope: Scope) -> dict:
        with connect_hub_database(self.database) as db:
            rows = db.execute(
                f"SELECT {_VIEW} FROM hub_support_views WHERE {_OWNER} ORDER BY name_key, view_id",
                (owner, scope),
            ).fetchall()
        return {"items": [_public(row) for row in rows]}

    def save(
        self,
        owner: str,
        scope: Scope,
        key: str,
        name: str,
        revision: int,
        filters: dict,
    ) -> dict:
        encoded = json.dumps(
            filters,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
        identity = (owner, scope, key)
        name_key = name.casefold()
        select = f"SELECT {_VIEW} FROM hub_support_views WHERE {_KEY}"
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute(select, identity).fetchone()
            if revision or current is not None:
                if (
                    revision == 0
                    and current["revision"] == 1
                    and current["name"] == name
                    and current["filters_json"] == encoded
                ):
                    return _public(current)
                _check_revision(current, revision)
            elif (
                db.execute(
                    f"SELECT COUNT(*) FROM hub_support_views WHERE {_OWNER}",
                    (owner, scope),
                ).fetchone()[0]
                >= _LIMIT
            ):
                raise HTTPException(409, "Saved support view limit reached")
            if (
                db.execute(
                    f"SELECT 1 FROM hub_support_views WHERE {_OWNER} AND name_key = ? AND view_id != ?",
                    (owner, scope, name_key, key),
                ).fetchone()
                is not None
            ):
                raise HTTPException(
                    409,
                    "A saved support view already has that name",
                )
            now = utc_now()
            if current is None:
                db.execute(
                    """
                    INSERT INTO hub_support_views
                        (owner_user_id, scope, view_id, name, name_key, filters_json, revision, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)
                    """,
                    (*identity, name, name_key, encoded, now, now),
                )
            else:
                db.execute(
                    f"""
                    UPDATE hub_support_views
                    SET name = ?, name_key = ?, filters_json = ?, revision = revision + 1, updated_at = ?
                    WHERE {_KEY}
                    """,
                    (name, name_key, encoded, now, *identity),
                )
            return _public(db.execute(select, identity).fetchone())

    def delete(
        self,
        owner: str,
        scope: Scope,
        key: str,
        revision: int,
    ) -> None:
        identity = (owner, scope, key)
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                f"SELECT revision FROM hub_support_views WHERE {_KEY}",
                identity,
            ).fetchone()
            _check_revision(row, revision)
            db.execute(f"DELETE FROM hub_support_views WHERE {_KEY}", identity)
