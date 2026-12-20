# -*- coding: utf-8 -*-
"""Employee-owned enterprise settings, scoped to the configured service."""

from __future__ import annotations

import builtins
import json
import sqlite3
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException

from .database import connect_hub_database, utc_now

_PRESET_COLUMNS = "preset_id, name, bases_json, top_k, is_default"
_PRESET_SCOPE = "owner_user_id = ? AND service_scope = ?"


class KnowledgePresetStore:
    """Persist search settings without questions or retrieved content."""

    def __init__(self, database: Path, scope: str):
        self.database = database
        self.scope = scope

    @staticmethod
    def _preset(row: sqlite3.Row) -> dict:
        result = dict(row)
        result["bases"] = json.loads(result.pop("bases_json"))
        result["is_default"] = bool(result["is_default"])
        return result

    def list(self, owner: str) -> list[dict]:
        with connect_hub_database(self.database) as db:
            rows = db.execute(
                f"SELECT {_PRESET_COLUMNS} FROM hub_knowledge_presets "
                f"WHERE {_PRESET_SCOPE} ORDER BY is_default DESC, created_at DESC, preset_id",
                (owner, self.scope),
            ).fetchall()
        return [self._preset(row) for row in rows]

    def _get(self, db: sqlite3.Connection, owner: str, key: str) -> dict:
        row = db.execute(
            f"SELECT {_PRESET_COLUMNS} FROM hub_knowledge_presets "
            f"WHERE {_PRESET_SCOPE} AND preset_id = ?",
            (owner, self.scope, key),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "Knowledge preset unavailable")
        return self._preset(row)

    def get(self, owner: str, key: str) -> dict:
        with connect_hub_database(self.database) as db:
            return self._get(db, owner, key)

    def create(
        self,
        owner: str,
        name: str,
        bases: builtins.list[str],
        top_k: int,
    ) -> dict:
        key = str(uuid4())
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN IMMEDIATE")
            count = db.execute(
                f"SELECT COUNT(*) FROM hub_knowledge_presets WHERE {_PRESET_SCOPE}",
                (owner, self.scope),
            ).fetchone()[0]
            if count >= 20:
                raise HTTPException(409, "Knowledge preset limit reached")
            db.execute(
                """
                INSERT INTO hub_knowledge_presets
                    (owner_user_id, service_scope, preset_id, name, bases_json, top_k, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    owner,
                    self.scope,
                    key,
                    name,
                    json.dumps(bases),
                    top_k,
                    utc_now(),
                ),
            )
            return self._get(db, owner, key)

    def rename(self, owner: str, key: str, name: str) -> dict:
        with connect_hub_database(self.database) as db:
            db.execute(
                f"UPDATE hub_knowledge_presets SET name = ? WHERE {_PRESET_SCOPE} AND preset_id = ?",
                (name, owner, self.scope, key),
            )
            return self._get(db, owner, key)

    def replace_scope(
        self,
        owner: str,
        key: str,
        bases: builtins.list[str],
        top_k: int,
    ) -> dict:
        with connect_hub_database(self.database) as db:
            db.execute(
                f"UPDATE hub_knowledge_presets SET bases_json = ?, top_k = ? "
                f"WHERE {_PRESET_SCOPE} AND preset_id = ?",
                (json.dumps(bases), top_k, owner, self.scope, key),
            )
            return self._get(db, owner, key)

    def set_default(self, owner: str, key: str, enabled: bool) -> dict:
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN IMMEDIATE")
            self._get(db, owner, key)
            if enabled:
                db.execute(
                    f"UPDATE hub_knowledge_presets SET is_default = 0 WHERE {_PRESET_SCOPE} AND is_default = 1",
                    (owner, self.scope),
                )
            db.execute(
                f"UPDATE hub_knowledge_presets SET is_default = ? WHERE {_PRESET_SCOPE} AND preset_id = ?",
                (enabled, owner, self.scope, key),
            )
            return self._get(db, owner, key)

    def delete(self, owner: str, key: str) -> None:
        with connect_hub_database(self.database) as db:
            result = db.execute(
                f"DELETE FROM hub_knowledge_presets WHERE {_PRESET_SCOPE} AND preset_id = ?",
                (owner, self.scope, key),
            )
            if result.rowcount == 0:
                raise HTTPException(404, "Knowledge preset unavailable")


_BOOKMARK_SCOPE = "owner_user_id = ? AND service_scope = ?"
_REFERENCE_LIMIT = 50


def _copy_refs(
    database: Path,
    table: str,
    column: str,
    scope: str,
    owner: str,
    rows: list[dict],
) -> int:
    with connect_hub_database(database) as db:
        db.execute("BEGIN IMMEDIATE")
        keys = {
            row[0]
            for row in db.execute(
                f"SELECT {column} FROM {table} WHERE {_BOOKMARK_SCOPE}",
                (owner, scope),
            )
        }
        additions = [row for row in rows if row[column] not in keys][
            : max(0, _REFERENCE_LIMIT - len(keys))
        ]
        db.executemany(
            f"INSERT INTO {table} (owner_user_id, service_scope, {column}, created_at) "
            "VALUES (?, ?, ?, ?)",
            [
                (owner, scope, row[column], row["created_at"])
                for row in additions
            ],
        )
    return len(additions)


class JiraBookmarkStore:
    """Persist only issue keys and timestamps, never Jira issue data."""

    def __init__(self, database: Path, scope: str):
        self.database = database
        self.scope = scope

    def list(self, owner: str) -> list[dict]:
        with connect_hub_database(self.database) as db:
            rows = db.execute(
                f"SELECT issue_key, created_at FROM hub_jira_bookmarks WHERE {_BOOKMARK_SCOPE} "
                "ORDER BY created_at DESC, issue_key",
                (owner, self.scope),
            ).fetchall()
        return [dict(row) for row in rows]

    def exists(self, owner: str, key: str) -> bool:
        with connect_hub_database(self.database) as db:
            return (
                db.execute(
                    f"SELECT 1 FROM hub_jira_bookmarks WHERE {_BOOKMARK_SCOPE} AND issue_key = ?",
                    (owner, self.scope, key),
                ).fetchone()
                is not None
            )

    def existing(self, owner: str, keys: builtins.list[str]) -> set[str]:
        placeholders = ",".join("?" for _ in keys)
        with connect_hub_database(self.database) as db:
            rows = db.execute(
                f"SELECT issue_key FROM hub_jira_bookmarks WHERE {_BOOKMARK_SCOPE} "
                f"AND issue_key IN ({placeholders})",
                (owner, self.scope, *keys),
            ).fetchall()
        return {row["issue_key"] for row in rows}

    def save(self, owner: str, key: str) -> None:
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute(
                f"SELECT issue_key FROM hub_jira_bookmarks WHERE {_BOOKMARK_SCOPE}",
                (owner, self.scope),
            ).fetchall()
            if any(row["issue_key"] == key for row in current):
                return
            if len(current) >= _REFERENCE_LIMIT:
                raise HTTPException(409, "Jira bookmark limit reached")
            db.execute(
                "INSERT INTO hub_jira_bookmarks (owner_user_id, service_scope, issue_key, created_at) "
                "VALUES (?, ?, ?, ?)",
                (owner, self.scope, key, utc_now()),
            )

    def copy(self, owner: str, rows: builtins.list[dict]) -> int:
        return _copy_refs(
            self.database,
            "hub_jira_bookmarks",
            "issue_key",
            self.scope,
            owner,
            rows,
        )

    def delete(self, owner: str, key: str) -> None:
        self.delete_many(owner, [key])

    def delete_many(self, owner: str, keys: builtins.list[str]) -> None:
        placeholders = ",".join("?" for _ in keys)
        with connect_hub_database(self.database) as db:
            result = db.execute(
                f"DELETE FROM hub_jira_bookmarks WHERE {_BOOKMARK_SCOPE} "
                f"AND issue_key IN ({placeholders})",
                (owner, self.scope, *keys),
            )
            if result.rowcount != len(keys):
                raise HTTPException(404, "Jira bookmark unavailable")


class GitLabFavoriteStore:
    """Keep private project references under one Hub and GitLab connection."""

    def __init__(self, database: Path, scope: str):
        self.database = database
        self.scope = scope

    def list(self, owner: str) -> list[dict]:
        with connect_hub_database(self.database) as db:
            rows = db.execute(
                f"SELECT project_id, created_at FROM hub_gitlab_favorites WHERE {_BOOKMARK_SCOPE} "
                "ORDER BY created_at DESC, project_id",
                (owner, self.scope),
            ).fetchall()
        return [dict(row) for row in rows]

    def save(self, owner: str, project: str) -> None:
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute(
                f"SELECT 1 FROM hub_gitlab_favorites WHERE {_BOOKMARK_SCOPE} AND project_id = ?",
                (owner, self.scope, project),
            ).fetchone():
                return
            count = db.execute(
                f"SELECT COUNT(*) FROM hub_gitlab_favorites WHERE {_BOOKMARK_SCOPE}",
                (owner, self.scope),
            ).fetchone()[0]
            if count >= _REFERENCE_LIMIT:
                raise HTTPException(409, "GitLab favorite limit reached")
            db.execute(
                "INSERT INTO hub_gitlab_favorites (owner_user_id, service_scope, project_id, created_at) "
                "VALUES (?, ?, ?, ?)",
                (owner, self.scope, project, utc_now()),
            )

    def copy(self, owner: str, rows: builtins.list[dict]) -> int:
        return _copy_refs(
            self.database,
            "hub_gitlab_favorites",
            "project_id",
            self.scope,
            owner,
            rows,
        )

    def delete(self, owner: str, project: str) -> None:
        with connect_hub_database(self.database) as db:
            result = db.execute(
                f"DELETE FROM hub_gitlab_favorites WHERE {_BOOKMARK_SCOPE} AND project_id = ?",
                (owner, self.scope, project),
            )
            if not result.rowcount:
                raise HTTPException(404, "GitLab favorite unavailable")
