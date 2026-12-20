"""Versioned, read-only workflow definitions and project grants."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from ..enterprise_chat import (
    MAX_SKILL_INSTRUCTIONS,
    QUERY_ID_PATTERN,
    READ_OPERATIONS,
    ReadOperation,
)
from .auth import HubUser
from .database import connect_hub_database, utc_now
from .operations import HubOperationsStore

SkillId = Annotated[str, StringConstraints(pattern=QUERY_ID_PATTERN)]
SkillVersion = Annotated[int, Field(strict=True, ge=1, le=2_147_483_647)]
_PAGE_SIZE = 20


class SkillDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=100),
    ]
    description: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=400),
    ]
    instructions: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            min_length=1,
            max_length=MAX_SKILL_INSTRUCTIONS,
        ),
    ]
    operations: list[ReadOperation] = Field(
        min_length=1, max_length=len(READ_OPERATIONS)
    )

    @field_validator("operations")
    @classmethod
    def unique_operations(
        cls, values: list[ReadOperation]
    ) -> list[ReadOperation]:
        return sorted(set(values))


class SkillRevision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: int = Field(strict=True, ge=0, le=2_147_483_647)


class SkillDraft(SkillRevision):
    definition: SkillDefinition


class SkillGrantUpdate(SkillRevision):
    mode: Literal["latest", "fixed", "disabled"]
    version: SkillVersion | None = None

    @model_validator(mode="after")
    def fixed_version_only(self):
        if (self.mode == "fixed") != (self.version is not None):
            raise ValueError("Select a version for a fixed grant")
        return self


class SkillChoice(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: SkillId
    version: SkillVersion


@dataclass(frozen=True)
class ActiveSkill:
    choice: SkillChoice
    grant_epoch: str
    definition: SkillDefinition
    operations: tuple[ReadOperation, ...]

    def claim(self) -> dict:
        return {**self.choice.model_dump(), "grant": self.grant_epoch}

    def summary(self) -> dict:
        return {
            **self.choice.model_dump(),
            "name": self.definition.name,
            "description": self.definition.description,
            "operations": list(self.operations),
        }


class ProjectSkillStore:
    """Own shared skills. Consumers must authenticate and resolve a project first."""

    def __init__(
        self, operations: HubOperationsStore, scope: str, services: set[str]
    ):
        self.operations = operations
        self.database = operations.database_path
        self.scope = scope
        self.services = frozenset(services)

    @staticmethod
    def _skill(db: sqlite3.Connection, skill: str) -> sqlite3.Row:
        row = db.execute(
            "SELECT * FROM hub_enterprise_skills WHERE skill_id = ?",
            (skill,),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "Project skill unavailable")
        return row

    @staticmethod
    def _check(row: sqlite3.Row, expected: int) -> None:
        if row["revision"] != expected:
            raise HTTPException(
                409, "Project skill has changed. Reload and try again."
            )

    @staticmethod
    def _version(
        db: sqlite3.Connection, skill: str, version: int | None
    ) -> sqlite3.Row | None:
        return db.execute(
            "SELECT * FROM hub_enterprise_skill_versions WHERE skill_id = ? "
            "AND (? IS NULL OR version = ?) ORDER BY version DESC LIMIT 1",
            (skill, version, version),
        ).fetchone()

    @staticmethod
    def _versions(
        db: sqlite3.Connection, skill: str, before: int | None = None
    ) -> dict:
        rows = db.execute(
            "SELECT version, published_at, withdrawn_at, json_extract(content_json, '$.name') AS name "
            "FROM hub_enterprise_skill_versions WHERE skill_id = ? AND (? IS NULL OR version < ?) "
            "ORDER BY version DESC LIMIT ?",
            (skill, before, before, _PAGE_SIZE + 1),
        ).fetchall()
        items = [dict(row) for row in rows[:_PAGE_SIZE]]
        return {
            "items": items,
            "next_before": items[-1]["version"]
            if len(rows) > _PAGE_SIZE
            else None,
        }

    def _detail(self, db: sqlite3.Connection, skill: str) -> dict:
        row = self._skill(db, skill)
        return {
            "id": skill,
            "revision": row["revision"],
            "draft": SkillDefinition.model_validate_json(
                row["draft_json"]
            ).model_dump(),
            "versions": self._versions(db, skill),
            "grants": [
                dict(grant)
                for grant in db.execute(
                    "SELECT g.project_id, p.name AS project_name, g.version "
                    "FROM hub_enterprise_skill_grants AS g JOIN hub_enterprise_projects AS p USING(project_id) "
                    "WHERE g.skill_id = ? ORDER BY p.name COLLATE NOCASE, g.project_id",
                    (skill,),
                )
            ],
        }

    def list_catalog(self) -> list[dict]:
        with connect_hub_database(self.database) as db:
            return [
                dict(row)
                for row in db.execute(
                    "SELECT skill_id AS id, json_extract(draft_json, '$.name') AS name, revision, updated_at "
                    "FROM hub_enterprise_skills ORDER BY name COLLATE NOCASE, skill_id",
                )
            ]

    def detail(self, skill: str) -> dict:
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN")
            return self._detail(db, skill)

    def versions(self, skill: str, before: int | None) -> dict:
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN")
            self._skill(db, skill)
            return self._versions(db, skill, before)

    def inspect_version(self, skill: str, version: int) -> dict:
        with connect_hub_database(self.database) as db:
            row = self._version(db, skill, version)
            if row is None:
                raise HTTPException(404, "Project skill version unavailable")
            return {
                "version": version,
                "published_at": row["published_at"],
                "withdrawn_at": row["withdrawn_at"],
                "definition": SkillDefinition.model_validate_json(
                    row["content_json"]
                ).model_dump(),
            }

    def _record(
        self,
        db: sqlite3.Connection,
        skill: str,
        admin: HubUser,
        action: str,
        **detail,
    ) -> dict:
        result = self._detail(db, skill)
        self.operations.record(
            actor_user_id=admin.user_id,
            actor_username=admin.username,
            action=action,
            resource_type="enterprise_project_skill",
            resource_id=skill,
            detail={"revision": result["revision"], **detail},
            connection=db,
        )
        return result

    @staticmethod
    def _advance(db: sqlite3.Connection, skill: str) -> None:
        db.execute(
            "UPDATE hub_enterprise_skills SET revision = revision + 1, updated_at = ? WHERE skill_id = ?",
            (utc_now(), skill),
        )

    def create(self, body: SkillDraft, admin: HubUser) -> dict:
        if body.revision != 0:
            raise HTTPException(
                409, "New project skills start at revision zero"
            )
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN IMMEDIATE")
            skill = uuid4().hex
            db.execute(
                "INSERT INTO hub_enterprise_skills(skill_id, revision, draft_json, updated_at) VALUES (?, 1, ?, ?)",
                (skill, body.definition.model_dump_json(), utc_now()),
            )
            return self._record(
                db, skill, admin, "enterprise.skill.draft.create"
            )

    def _write_draft(
        self,
        db: sqlite3.Connection,
        row: sqlite3.Row,
        content: str,
        admin: HubUser,
        **detail,
    ) -> dict:
        skill = row["skill_id"]
        if row["draft_json"] == content:
            return self._detail(db, skill)
        db.execute(
            "UPDATE hub_enterprise_skills SET draft_json = ? WHERE skill_id = ?",
            (content, skill),
        )
        self._advance(db, skill)
        return self._record(
            db, skill, admin, "enterprise.skill.draft.update", **detail
        )

    def save(self, skill: str, body: SkillDraft, admin: HubUser) -> dict:
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._skill(db, skill)
            self._check(row, body.revision)
            return self._write_draft(
                db, row, body.definition.model_dump_json(), admin
            )

    def copy_version(
        self, skill: str, version: int, body: SkillRevision, admin: HubUser
    ) -> dict:
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._skill(db, skill)
            self._check(row, body.revision)
            source = self._version(db, skill, version)
            if source is None:
                raise HTTPException(404, "Project skill version unavailable")
            return self._write_draft(
                db, row, source["content_json"], admin, copied_version=version
            )

    def publish(self, skill: str, body: SkillRevision, admin: HubUser) -> dict:
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._skill(db, skill)
            self._check(row, body.revision)
            last = self._version(db, skill, None)
            if (
                last is not None
                and last["withdrawn_at"] is None
                and row["draft_json"] == last["content_json"]
            ):
                return self._detail(db, skill)
            version = 1 if last is None else last["version"] + 1
            db.execute(
                "INSERT INTO hub_enterprise_skill_versions(skill_id, version, content_json, published_at) "
                "VALUES (?, ?, ?, ?)",
                (skill, version, row["draft_json"], utc_now()),
            )
            self._advance(db, skill)
            return self._record(
                db, skill, admin, "enterprise.skill.publish", version=version
            )

    def withdraw(
        self, skill: str, version: int, body: SkillRevision, admin: HubUser
    ) -> dict:
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN IMMEDIATE")
            self._check(self._skill(db, skill), body.revision)
            row = self._version(db, skill, version)
            if row is None:
                raise HTTPException(404, "Project skill version unavailable")
            if row["withdrawn_at"] is not None:
                return self._detail(db, skill)
            db.execute(
                "UPDATE hub_enterprise_skill_versions SET withdrawn_at = ? WHERE skill_id = ? AND version = ?",
                (utc_now(), skill, version),
            )
            self._advance(db, skill)
            return self._record(
                db, skill, admin, "enterprise.skill.withdraw", version=version
            )

    def grant(
        self, skill: str, project: str, body: SkillGrantUpdate, admin: HubUser
    ) -> dict:
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN IMMEDIATE")
            self._check(self._skill(db, skill), body.revision)
            current = db.execute(
                "SELECT version FROM hub_enterprise_skill_grants WHERE skill_id = ? AND project_id = ?",
                (skill, project),
            ).fetchone()
            if body.mode == "disabled":
                if current is None:
                    return self._detail(db, skill)
            else:
                if (
                    db.execute(
                        "SELECT 1 FROM hub_enterprise_projects WHERE project_id = ? AND active = 1 AND connection_scope = ?",
                        (project, self.scope),
                    ).fetchone()
                    is None
                ):
                    raise HTTPException(404, "Active project unavailable")
                version = self._version(db, skill, body.version)
                if version is None or version["withdrawn_at"] is not None:
                    raise HTTPException(
                        409,
                        "Publish or select an available project skill version",
                    )
                if current is not None and current["version"] == body.version:
                    return self._detail(db, skill)
            db.execute(
                "DELETE FROM hub_enterprise_skill_grants WHERE skill_id = ? AND project_id = ?",
                (skill, project),
            )
            if body.mode != "disabled":
                db.execute(
                    "INSERT INTO hub_enterprise_skill_grants(project_id, skill_id, version, grant_epoch) "
                    "VALUES (?, ?, ?, ?)",
                    (project, skill, body.version, uuid4().hex),
                )
            self._advance(db, skill)
            return self._record(
                db,
                skill,
                admin,
                "enterprise.skill.grant",
                project_id=project,
                mode=body.mode,
                version=body.version,
            )

    def available(
        self,
        db: sqlite3.Connection,
        project: str,
        services: set[str],
        choice: SkillChoice | None = None,
        epoch: str | None = None,
    ) -> list[ActiveSkill]:
        # New sessions use the configured version. An existing session may retain
        # an older published version of a latest-mode grant until it is withdrawn.
        query = """
            SELECT v.*, g.grant_epoch FROM hub_enterprise_skill_grants AS g
            JOIN hub_enterprise_skill_versions AS v USING(skill_id)
            WHERE g.project_id = ? AND v.withdrawn_at IS NULL
              AND (g.version IS NULL OR g.version = v.version)
        """
        args: list[str | int] = [project]
        if epoch is None:
            query += """ AND v.version = COALESCE(g.version, (
                SELECT MAX(p.version) FROM hub_enterprise_skill_versions AS p WHERE p.skill_id = g.skill_id
            ))"""
        else:
            query += " AND g.grant_epoch = ?"
            args.append(epoch)
        if choice is not None:
            query += " AND v.skill_id = ? AND v.version = ?"
            args.extend((choice.id, choice.version))
        active = []
        current_services = services & self.services
        for row in db.execute(query + " ORDER BY v.skill_id", args):
            definition = SkillDefinition.model_validate_json(
                row["content_json"]
            )
            tools = tuple(
                op
                for op in definition.operations
                if op.split("/", 1)[0] in current_services
            )
            if tools:
                active.append(
                    ActiveSkill(
                        SkillChoice(
                            id=row["skill_id"], version=row["version"]
                        ),
                        row["grant_epoch"],
                        definition,
                        tools,
                    )
                )
        return active
