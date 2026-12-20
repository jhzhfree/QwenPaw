# -*- coding: utf-8 -*-
"""Project permissions, private session receipts and encrypted agent notes."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from itertools import product
from pathlib import Path
from typing import Annotated
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
)

from ..enterprise_chat import QUERY_ID_PATTERN
from .auth import HubUser
from .database import connect_hub_database, utc_now
from .enterprise import EnterpriseAccess, KnowledgeBaseId, OrderId, Project
from .gitlab import GitLabProjectId
from .operations import HubOperationsStore
from .project_skills import ActiveSkill, ProjectSkillStore, SkillChoice

PROJECT_NOTE_CIPHER = "ENTERPRISE_PROJECT_NOTE_CIPHER"
ProjectId = Annotated[str, StringConstraints(pattern=QUERY_ID_PATTERN)]
AgentId = Annotated[str, StringConstraints(min_length=1, max_length=128)]
Title = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=100),
]
_SCOPE = "project_id = ? AND owner_user_id = ? AND membership_epoch = ? AND policy_epoch = ?"
_NOTE_ID = (
    "project_id",
    "owner_user_id",
    "membership_epoch",
    "policy_epoch",
    "agent_id",
)
_VISIBLE_PROJECT = """
    SELECT p.*, m.owner_user_id, m.membership_epoch
    FROM hub_enterprise_projects AS p
    JOIN hub_enterprise_project_members AS m USING (project_id)
    WHERE m.owner_user_id = ? AND p.active = 1 AND p.connection_scope = ?
"""


class ProjectResources(BaseModel):
    model_config = ConfigDict(extra="forbid")

    knowledge: list[KnowledgeBaseId] = Field(
        default_factory=list,
        max_length=30,
    )
    jira: list[Project] = Field(default_factory=list, max_length=30)
    gitlab: list[GitLabProjectId] = Field(default_factory=list, max_length=30)
    oa: list[OrderId] = Field(default_factory=list, max_length=30)

    @field_validator("knowledge", "jira", "gitlab", "oa")
    @classmethod
    def canonicalize(cls, values: list[str]) -> list[str]:
        return sorted(set(values))

    def allows(self, service: str, resource: str) -> bool:
        return resource in getattr(self, service, ())


class ProjectUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Title
    active: bool = Field(default=True, strict=True)
    revision: int = Field(ge=0, strict=True)
    member_ids: list[ProjectId] = Field(default_factory=list, max_length=200)
    resources: ProjectResources = Field(default_factory=ProjectResources)


class ProjectSessionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Title
    agent_id: AgentId
    skill: SkillChoice | None = None


class ProjectNoteUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: int = Field(ge=0, strict=True)
    text: str = Field(max_length=2000)


@dataclass(frozen=True)
class ProjectGrant:
    project_id: str
    owner_user_id: str
    membership_epoch: str
    policy_epoch: str
    resources: ProjectResources

    @property
    def identity(self) -> tuple[str, str, str, str]:
        return (
            self.project_id,
            self.owner_user_id,
            self.membership_epoch,
            self.policy_epoch,
        )


@dataclass(frozen=True)
class ProjectTurn:
    grant: ProjectGrant
    session_id: str
    agent_id: str
    skill: ActiveSkill | None = None

    def claim(self) -> dict:
        return {
            "id": self.grant.project_id,
            "membership": self.grant.membership_epoch,
            "policy": self.grant.policy_epoch,
            "session": self.session_id,
            "agent": self.agent_id,
            **(
                {"skill": self.skill.claim()} if self.skill is not None else {}
            ),
        }


def connection_scope(
    access: EnterpriseAccess, endpoints: dict[str, str] | None = None
) -> str:
    """Bind a project to its configured enterprise services and organization model."""
    identity = (
        access.issuer,
        access.settings.instance,
        access.akb_origin,
        access.knowledge.audience if access.knowledge else None,
        access.knowledge.fixed_base if access.knowledge else None,
        access.endpoints if endpoints is None else endpoints,
        access.settings.chat_model_id,
    )
    return hashlib.sha256(
        json.dumps(identity, sort_keys=True).encode(),
    ).hexdigest()


def cutover_project_scope(access: EnterpriseAccess, database: Path) -> str:
    if not access.cutover_pairs:
        return connection_scope(access)
    services = tuple(access.cutover_pairs)
    pairs = tuple(access.cutover_pairs.values())
    equivalent = [
        connection_scope(
            access, {**access.endpoints, **dict(zip(services, routes))}
        )
        for routes in product(*pairs)
    ]
    scope = equivalent[0]
    # The configured pairs identify the same business installations. Keep the
    # existing project policy and membership epochs through either switch.
    placeholders = ",".join("?" for _ in equivalent)
    with connect_hub_database(database) as db:
        db.execute(
            f"UPDATE hub_enterprise_projects SET connection_scope = ? "
            f"WHERE connection_scope IN ({placeholders}) AND connection_scope <> ?",
            (scope, *equivalent, scope),
        )
    return scope


def open_project_note(cipher: Fernet, row: sqlite3.Row) -> str:
    """Check that a note belongs to the project, permission epoch and agent."""
    value = json.loads(cipher.decrypt(row["encrypted_note"]))
    if not isinstance(value, dict) or value.get("identity") != [
        row[key] for key in _NOTE_ID
    ]:
        raise ValueError("Project note scope does not match")
    text = value.get("text")
    if not isinstance(text, str) or len(text) > 2000:
        raise ValueError("Project note is invalid")
    return text


class ProjectStore:
    """Authoritative project state. Each operation verifies membership or uses an admin route."""

    def __init__(
        self,
        operations: HubOperationsStore,
        scope: str,
        cipher: Fernet,
        skills: ProjectSkillStore | None = None,
    ):
        self.database: Path = operations.database_path
        self.operations = operations
        self.scope = scope
        self.cipher = cipher
        self.skills = skills

    def _visible(
        self,
        db: sqlite3.Connection,
        user: str,
        project: str,
    ) -> sqlite3.Row:
        row = db.execute(
            f"{_VISIBLE_PROJECT} AND p.project_id = ?",
            (user, self.scope, project),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "Project unavailable")
        return row

    @staticmethod
    def _grant(row: sqlite3.Row) -> ProjectGrant:
        return ProjectGrant(
            row["project_id"],
            row["owner_user_id"],
            row["membership_epoch"],
            row["policy_epoch"],
            ProjectResources.model_validate_json(row["resources_json"]),
        )

    @staticmethod
    def _project(row: sqlite3.Row) -> dict:
        return {
            "id": row["project_id"],
            "name": row["name"],
            "resources": json.loads(row["resources_json"]),
        }

    def _admin_project(self, db: sqlite3.Connection, row: sqlite3.Row) -> dict:
        members = db.execute(
            "SELECT owner_user_id FROM hub_enterprise_project_members "
            "WHERE project_id = ? ORDER BY owner_user_id",
            (row["project_id"],),
        ).fetchall()
        return {
            **self._project(row),
            "revision": row["revision"],
            "active": bool(row["active"]),
            "connection_matches": row["connection_scope"] == self.scope,
            "member_ids": [item[0] for item in members],
            "updated_at": row["updated_at"],
        }

    def list_for_employee(self, user: str) -> list[dict]:
        with connect_hub_database(self.database) as db:
            return [
                self._project(row)
                for row in db.execute(
                    f"{_VISIBLE_PROJECT} ORDER BY p.name COLLATE NOCASE, p.project_id",
                    (user, self.scope),
                )
            ]

    def list_for_admin(self) -> list[dict]:
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN")
            return [
                self._admin_project(db, row)
                for row in db.execute(
                    "SELECT * FROM hub_enterprise_projects ORDER BY active DESC, name COLLATE NOCASE, project_id",
                )
            ]

    def put(self, project: str, body: ProjectUpdate, admin: HubUser) -> dict:
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute(
                "SELECT * FROM hub_enterprise_projects WHERE project_id = ?",
                (project,),
            ).fetchone()
            revision = 0 if current is None else current["revision"]
            if revision != body.revision:
                raise HTTPException(
                    409,
                    "Project has changed. Reload and try again.",
                )
            if (
                current is None
                and db.execute(
                    "SELECT COUNT(*) FROM hub_enterprise_projects",
                ).fetchone()[0]
                >= 100
            ):
                raise HTTPException(409, "Project limit reached")
            members = set(body.member_ids)
            existing = {
                row[0]
                for row in db.execute(
                    "SELECT owner_user_id FROM hub_enterprise_project_members WHERE project_id = ?",
                    (project,),
                )
            }
            new_members = sorted(members - existing)
            for member in new_members:
                if (
                    db.execute(
                        "SELECT 1 FROM hub_users WHERE user_id = ? AND disabled = 0 AND deleted_at IS NULL",
                        (member,),
                    ).fetchone()
                    is None
                ):
                    raise HTTPException(
                        422,
                        "A selected employee is unavailable",
                    )
            resources = body.resources.model_dump_json()
            active = int(body.active)
            same_policy = (
                current is not None
                and current["active"] == active
                and current["connection_scope"] == self.scope
                and current["resources_json"] == resources
            )
            policy = current["policy_epoch"] if same_policy else uuid4().hex
            if (
                same_policy
                and current["name"] == body.name
                and members == existing
            ):
                return self._admin_project(db, current)
            row = db.execute(
                "INSERT INTO hub_enterprise_projects VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(project_id) DO UPDATE SET name=excluded.name, active=excluded.active, "
                "revision=excluded.revision, policy_epoch=excluded.policy_epoch, "
                "connection_scope=excluded.connection_scope, resources_json=excluded.resources_json, "
                "updated_at=excluded.updated_at RETURNING *",
                (
                    project,
                    body.name,
                    active,
                    revision + 1,
                    policy,
                    self.scope,
                    resources,
                    utc_now(),
                ),
            ).fetchone()
            db.executemany(
                "DELETE FROM hub_enterprise_project_members WHERE project_id = ? AND owner_user_id = ?",
                [(project, user) for user in existing - members],
            )
            db.executemany(
                "INSERT INTO hub_enterprise_project_members VALUES (?, ?, ?)",
                [(project, user, uuid4().hex) for user in new_members],
            )
            self.operations.record(
                actor_user_id=admin.user_id,
                actor_username=admin.username,
                action="enterprise.project.update",
                resource_type="enterprise_project",
                resource_id=project,
                detail={
                    "revision": row["revision"],
                    "active": body.active,
                    "member_count": len(members),
                },
                connection=db,
            )
            return self._admin_project(db, row)

    @staticmethod
    def _session(
        db: sqlite3.Connection,
        grant: ProjectGrant,
        session: str,
    ) -> sqlite3.Row:
        row = db.execute(
            f"SELECT * FROM hub_enterprise_project_sessions WHERE {_SCOPE} AND session_id = ?",
            (*grant.identity, session),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "Project session unavailable")
        return row

    def _turn(
        self,
        db: sqlite3.Connection,
        owner: str,
        project: str,
        session: str,
    ) -> ProjectTurn:
        grant = self._grant(self._visible(db, owner, project))
        row = self._session(db, grant, session)
        selected = db.execute(
            "SELECT skill_id, version, grant_epoch FROM hub_enterprise_session_skills WHERE session_id = ?",
            (session,),
        ).fetchone()
        skill = None
        if selected is not None:
            skill = self._select_skill(
                db,
                grant,
                SkillChoice(
                    id=selected["skill_id"],
                    version=selected["version"],
                ),
                selected["grant_epoch"],
            )
        return ProjectTurn(grant, session, row["agent_id"], skill)

    @staticmethod
    def _skill_services(grant: ProjectGrant) -> set[str]:
        return {service for service, keys in grant.resources if keys}

    def _select_skill(
        self,
        db: sqlite3.Connection,
        grant: ProjectGrant,
        choice: SkillChoice,
        epoch: str | None = None,
    ) -> ActiveSkill:
        if self.skills is None:
            raise HTTPException(404, "Project skills are unavailable")
        allowed = self.skills.available(
            db,
            grant.project_id,
            self._skill_services(grant),
            choice,
            epoch,
        )
        if not allowed:
            raise HTTPException(403, "Project skill version is unavailable")
        return allowed[0]

    def discover_skills(self, owner: str, project: str) -> list[dict]:
        if self.skills is None:
            raise HTTPException(404, "Project skills are unavailable")
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN")
            grant = self._grant(self._visible(db, owner, project))
            return [
                skill.summary()
                for skill in self.skills.available(
                    db,
                    project,
                    self._skill_services(grant),
                )
            ]

    def turn(self, owner: str, project: str, session: str) -> ProjectTurn:
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN")
            return self._turn(db, owner, project, session)

    def _assert_current(
        self,
        db: sqlite3.Connection,
        turn: ProjectTurn,
    ) -> None:
        current = self._turn(
            db,
            turn.grant.owner_user_id,
            turn.grant.project_id,
            turn.session_id,
        )
        if current.claim() != turn.claim():
            raise HTTPException(404, "Project session unavailable")

    def assert_current(self, turn: ProjectTurn) -> None:
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN")
            self._assert_current(db, turn)

    def sessions(self, owner: str, project: str) -> list[dict]:
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN")
            grant = self._grant(self._visible(db, owner, project))
            return [
                {
                    "id": row["id"],
                    "title": row["title"],
                    "agent_id": row["agent_id"],
                    "created_at": row["created_at"],
                    **(
                        {
                            "skill": {
                                "id": row["skill_id"],
                                "version": row["version"],
                                "name": row["skill_name"],
                            },
                        }
                        if row["skill_id"] is not None
                        else {}
                    ),
                }
                for row in db.execute(
                    "SELECT s.session_id AS id, s.title, s.agent_id, s.created_at, k.skill_id, k.version, "
                    "json_extract(v.content_json, '$.name') AS skill_name "
                    "FROM hub_enterprise_project_sessions AS s "
                    "LEFT JOIN hub_enterprise_session_skills AS k USING (session_id) "
                    "LEFT JOIN hub_enterprise_skill_versions AS v ON v.skill_id = k.skill_id AND v.version = k.version "
                    f"WHERE {_SCOPE} ORDER BY s.created_at DESC, s.session_id",
                    grant.identity,
                )
            ]

    def create_session(
        self,
        owner: str,
        project: str,
        body: ProjectSessionCreate,
    ) -> dict:
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN IMMEDIATE")
            grant = self._grant(self._visible(db, owner, project))
            count = db.execute(
                f"SELECT COUNT(*) FROM hub_enterprise_project_sessions WHERE {_SCOPE}",
                grant.identity,
            ).fetchone()[0]
            if count >= 30:
                raise HTTPException(409, "Project session limit reached")
            skill = (
                self._select_skill(db, grant, body.skill)
                if body.skill is not None
                else None
            )
            key, now = uuid4().hex, utc_now()
            db.execute(
                "INSERT INTO hub_enterprise_project_sessions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (key, *grant.identity, body.agent_id, body.title, now),
            )
            result = {
                "id": key,
                "agent_id": body.agent_id,
                "title": body.title,
                "created_at": now,
            }
            if skill is not None:
                choice = skill.choice.model_dump()
                db.execute(
                    "INSERT INTO hub_enterprise_session_skills(session_id, skill_id, version, grant_epoch) "
                    "VALUES (?, ?, ?, ?)",
                    (
                        key,
                        skill.choice.id,
                        skill.choice.version,
                        skill.grant_epoch,
                    ),
                )
                result["skill"] = {**choice, "name": skill.definition.name}
            return result

    def delete_session(self, owner: str, project: str, session: str) -> None:
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN IMMEDIATE")
            grant = self._grant(self._visible(db, owner, project))
            self._session(db, grant, session)
            db.execute(
                "DELETE FROM hub_enterprise_project_sessions WHERE session_id = ?",
                (session,),
            )

    def record(
        self,
        turn: ProjectTurn,
        query: str,
        status: int,
        duration_ms: int,
    ) -> None:
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN IMMEDIATE")
            self._assert_current(db, turn)
            self.record_receipt(db, turn, query, status, duration_ms)

    @staticmethod
    def record_receipt(
        db: sqlite3.Connection,
        turn: ProjectTurn,
        query: str,
        status: int,
        duration_ms: int,
    ) -> None:
        """Record a receipt within the caller's current project transaction."""
        db.execute(
            "INSERT INTO hub_enterprise_project_receipts(query_id,session_id,status,duration_ms,created_at) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT(query_id) DO NOTHING",
            (query, turn.session_id, status, duration_ms, utc_now()),
        )
        db.execute(
            "DELETE FROM hub_enterprise_project_receipts WHERE sequence IN "
            "(SELECT sequence FROM hub_enterprise_project_receipts WHERE session_id = ? "
            "ORDER BY sequence DESC LIMIT -1 OFFSET 50)",
            (turn.session_id,),
        )

    def receipts(self, owner: str, project: str, session: str) -> list[dict]:
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN")
            self._turn(db, owner, project, session)
            return [
                dict(row)
                for row in db.execute(
                    "SELECT query_id,status,duration_ms,created_at FROM hub_enterprise_project_receipts "
                    "WHERE session_id = ? ORDER BY sequence DESC",
                    (session,),
                )
            ]

    def _note(self, db: sqlite3.Connection, turn: ProjectTurn) -> dict:
        row = db.execute(
            f"SELECT * FROM hub_enterprise_project_notes WHERE {_SCOPE} AND agent_id = ?",
            (*turn.grant.identity, turn.agent_id),
        ).fetchone()
        if row is None:
            return {"text": "", "revision": 0}
        try:
            return {
                "text": open_project_note(self.cipher, row),
                "revision": row["revision"],
            }
        except (ValueError, InvalidToken) as error:
            raise HTTPException(503, "Project note unavailable") from error

    def note(self, turn: ProjectTurn) -> dict:
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN")
            self._assert_current(db, turn)
            return self._note(db, turn)

    def put_note(
        self,
        owner: str,
        project: str,
        session: str,
        body: ProjectNoteUpdate,
    ) -> dict:
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN IMMEDIATE")
            turn = self._turn(db, owner, project, session)
            current = self._note(db, turn)
            if current["revision"] != body.revision:
                raise HTTPException(
                    409,
                    "Project note has changed. Reload and try again.",
                )
            if current["text"] == body.text:
                return current
            if (
                body.revision == 0
                and db.execute(
                    f"SELECT COUNT(*) FROM hub_enterprise_project_notes WHERE {_SCOPE}",
                    turn.grant.identity,
                ).fetchone()[0]
                >= 30
            ):
                raise HTTPException(409, "Project note limit reached")
            identity = (*turn.grant.identity, turn.agent_id)
            ciphertext = self.cipher.encrypt(
                json.dumps(
                    {"identity": identity, "text": body.text},
                    ensure_ascii=False,
                ).encode(),
            )
            updated = body.revision + 1
            db.execute(
                "INSERT INTO hub_enterprise_project_notes VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(project_id,owner_user_id,membership_epoch,policy_epoch,agent_id) "
                "DO UPDATE SET encrypted_note=excluded.encrypted_note, revision=excluded.revision",
                (*identity, ciphertext, updated),
            )
            return {"text": body.text, "revision": updated}
