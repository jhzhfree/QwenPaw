"""Project-owned delivery work, assignments and immutable activity records."""

from __future__ import annotations

import json
import sqlite3
from uuid import uuid4

from fastapi import HTTPException

from .auth import HubAuthService, HubUser
from .database import connect_hub_database, utc_now
from .delivery_workflow import (
    COMMIT_STAGES,
    GITLAB_EVIDENCE_MODES,
    REFERENCE_STAGES,
    WORKFLOWS,
    RolesUpdate,
    StageChange,
    StageResult,
    WorkCreate,
)
from .enterprise_projects import ProjectStore

GROUP_BOT_ID = "delivery-task-bot"


def _mentions(db: sqlite3.Connection, work: str, sequence: int, users: list[dict]) -> None:
    db.executemany(
        "INSERT INTO hub_delivery_group_mentions(work_id, user_id, revision) VALUES (?, ?, ?)",
        [(work, user["user_id"], sequence) for user in users],
    )


def _roles(db: sqlite3.Connection, project: str, user: str) -> dict[str, str]:
    return dict(
        db.execute(
            "SELECT r.role, r.grant_id FROM hub_delivery_roles AS r "
            "JOIN hub_users AS u ON u.user_id = r.owner_user_id "
            "WHERE r.project_id = ? AND r.owner_user_id = ? AND u.disabled = 0 AND u.deleted_at IS NULL",
            (project, user),
        ).fetchall()
    )


def _role_revision(db: sqlite3.Connection, project: str) -> int:
    row = db.execute(
        "SELECT revision FROM hub_delivery_role_config WHERE project_id = ?",
        (project,),
    ).fetchone()
    return row["revision"] if row else 0


def _advance_roles(db: sqlite3.Connection, project: str) -> None:
    db.execute(
        "INSERT INTO hub_delivery_role_config(project_id, revision) VALUES (?, 1) "
        "ON CONFLICT(project_id) DO UPDATE SET revision = revision + 1",
        (project,),
    )


def _team(db: sqlite3.Connection, project: str) -> dict:
    members = {
        row["user_id"]: {**dict(row), "roles": []}
        for row in db.execute(
            "SELECT u.user_id, u.username FROM hub_enterprise_project_members AS m "
            "JOIN hub_users AS u ON u.user_id = m.owner_user_id "
            "WHERE m.project_id = ? AND u.disabled = 0 AND u.deleted_at IS NULL "
            "ORDER BY u.username COLLATE NOCASE, u.user_id",
            (project,),
        )
    }
    for row in db.execute(
        "SELECT owner_user_id, role FROM hub_delivery_roles WHERE project_id = ? ORDER BY role",
        (project,),
    ):
        if row["owner_user_id"] in members:
            members[row["owner_user_id"]]["roles"].append(row["role"])
    return {
        "revision": _role_revision(db, project),
        "members": list(members.values()),
    }


def _stages(db: sqlite3.Connection, work: str) -> dict[str, sqlite3.Row]:
    return {
        row["stage_key"]: row
        for row in db.execute(
            "SELECT * FROM hub_delivery_stages WHERE work_id = ? ORDER BY position",
            (work,),
        )
    }


def _result(stage: sqlite3.Row) -> dict:
    return json.loads(stage["result_json"]) if stage["result_json"] else {}


def _prerequisites(stage: sqlite3.Row, stages: dict[str, sqlite3.Row]) -> bool:
    return all(
        stages[key]["state"] == "done" for key in json.loads(stage["requires_json"])
    )


def _evidence_fields(kind: str, key: str) -> list[str]:
    fields = ["reference"] if key in REFERENCE_STAGES else []
    if kind == "delivery":
        if key in COMMIT_STAGES:
            fields.append("commit")
        if key in ("package", "production"):
            fields.append("sha256")
        if key in ("test_environment", "backup", "production"):
            fields.append("target")
    return fields


def _reset_stages(
    db: sqlite3.Connection, stages: dict[str, sqlite3.Row], first: str
) -> list[str]:
    # Templates declare every dependency before the stage that consumes it.
    changes = {first}
    for key, stage in stages.items():
        if changes.intersection(json.loads(stage["requires_json"])):
            changes.add(key)
    reset = [key for key in stages if key in changes]
    db.executemany(
        "UPDATE hub_delivery_stages SET state = 'waiting', completed_by = NULL, "
        "completed_grant = NULL, result_json = NULL WHERE work_id = ? AND stage_key = ?",
        [(stages[key]["work_id"], key) for key in reset],
    )
    return reset


class DeliveryStore:
    def __init__(
        self,
        projects: ProjectStore,
        auth: HubAuthService,
        *,
        gitlab_execution: bool = False,
        gitlab_browse_url: str | None = None,
    ):
        self.projects = projects
        self.auth = auth
        self.gitlab_execution = gitlab_execution
        self.gitlab_browse_url = gitlab_browse_url

    def _connect(self) -> sqlite3.Connection:
        return connect_hub_database(self.projects.database)

    def _admin_project(self, db: sqlite3.Connection, project: str) -> None:
        if (
            db.execute(
                "SELECT 1 FROM hub_enterprise_projects WHERE project_id = ? AND connection_scope = ?",
                (project, self.projects.scope),
            ).fetchone()
            is None
        ):
            raise HTTPException(404, "Project unavailable")

    def team(self, project: str) -> dict:
        with self._connect() as db:
            db.execute("BEGIN")
            self._admin_project(db, project)
            return _team(db, project)

    def configure_team(self, project: str, body: RolesUpdate, admin: HubUser) -> dict:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._admin_project(db, project)
            team = _team(db, project)
            if team["revision"] != body.revision:
                raise HTTPException(
                    409, "Project roles changed. Refresh and try again."
                )
            member_ids = {member["user_id"] for member in team["members"]}
            if any(item.user_id not in member_ids for item in body.members):
                raise HTTPException(422, "Roles require an active project member")
            requested = {
                (item.user_id, role) for item in body.members for role in item.roles
            }
            current = {
                (row[0], row[1])
                for row in db.execute(
                    "SELECT owner_user_id, role FROM hub_delivery_roles WHERE project_id = ?",
                    (project,),
                )
            }
            if requested == current:
                return team
            db.executemany(
                "DELETE FROM hub_delivery_roles WHERE project_id = ? AND owner_user_id = ? AND role = ?",
                [(project, user, role) for user, role in current - requested],
            )
            db.executemany(
                "INSERT INTO hub_delivery_roles(project_id, owner_user_id, role, grant_id) VALUES (?, ?, ?, ?)",
                [
                    (project, user, role, uuid4().hex)
                    for user, role in requested - current
                ],
            )
            _advance_roles(db, project)
            self.projects.operations.record(
                actor_user_id=admin.user_id,
                actor_username=admin.username,
                action="delivery.team.update",
                resource_type="enterprise_delivery",
                resource_id=project,
                detail={
                    "added": len(requested - current),
                    "removed": len(current - requested),
                },
                connection=db,
            )
            return _team(db, project)

    def _require_roles(
        self, db: sqlite3.Connection, project: str, actor: HubUser
    ) -> dict[str, str]:
        self.projects._visible(db, actor.user_id, project)
        roles = _roles(db, project, actor.user_id)
        if not roles:
            raise HTTPException(403, "A project delivery role is required")
        return roles

    @staticmethod
    def _work(db: sqlite3.Connection, project: str, work: str) -> sqlite3.Row:
        row = db.execute(
            "SELECT * FROM hub_delivery_work WHERE project_id = ? AND work_id = ?",
            (project, work),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "Delivery work unavailable")
        return row

    def repository_access(
        self, project: str, work: str, actor: HubUser, asset: str
    ) -> tuple[str, str, str, frozenset[str]]:
        with self._connect() as db:
            db.execute("BEGIN")
            grant = self.projects._grant(
                self.projects._visible(db, actor.user_id, project)
            )
            roles = _roles(db, project, actor.user_id)
            if not roles or not grant.resources.allows("gitlab", asset):
                raise HTTPException(403, "Repository unavailable for this project role")
            item = self._work(db, project, work)
            if item["kind"] != "delivery":
                raise HTTPException(404, "Delivery repository unavailable")
            return (
                item["repository"],
                grant.membership_epoch,
                grant.policy_epoch,
                frozenset(roles.values()),
            )

    def board(self, project: str, actor: HubUser, page: int, mine: bool) -> dict:
        with self._connect() as db:
            db.execute("BEGIN")
            roles = self._require_roles(db, project, actor)
            role_filter = json.dumps(list(roles))
            rows = db.execute(
                "SELECT w.work_id, w.title, w.kind, w.updated_at, "
                "COUNT(s.stage_key) AS total_steps, SUM(s.state = 'done') AS done_steps, "
                "SUM(s.state = 'blocked') AS blocked_steps, "
                "(SELECT COUNT(*) FROM hub_delivery_group_mentions AS mention "
                "WHERE mention.work_id = w.work_id AND mention.user_id = ? AND mention.revision > "
                "COALESCE((SELECT seen.revision FROM hub_delivery_group_reads AS seen "
                "WHERE seen.work_id = w.work_id AND seen.user_id = mention.user_id), 0)) AS unread_mentions "
                "FROM hub_delivery_work AS w JOIN hub_delivery_stages AS s USING(work_id) "
                "WHERE w.project_id = ? AND (? = 0 OR EXISTS (SELECT 1 FROM hub_delivery_stages AS m "
                "WHERE m.work_id = w.work_id AND m.assignee_id = ? AND m.state <> 'done' "
                "AND m.role IN (SELECT value FROM json_each(?))) "
                "OR EXISTS (SELECT 1 FROM hub_delivery_subtasks AS child "
                "WHERE child.work_id = w.work_id AND child.assignee_id = ? AND child.state <> 'delivered' "
                "AND child.role IN (SELECT value FROM json_each(?)))) "
                "GROUP BY w.work_id ORDER BY unread_mentions DESC, w.updated_at DESC, w.work_id DESC LIMIT 31 OFFSET ?",
                (
                    actor.user_id,
                    project,
                    int(mine),
                    actor.user_id,
                    role_filter,
                    actor.user_id,
                    role_filter,
                    (page - 1) * 30,
                ),
            ).fetchall()
            return {
                "items": [dict(row) for row in rows[:30]],
                "more": len(rows) > 30,
                "roles": sorted(roles),
                "user_id": actor.user_id,
                "allowed_kinds": [
                    key
                    for key, workflow in WORKFLOWS.items()
                    if workflow.starters.intersection(roles)
                ],
            }

    def _detail(
        self,
        db: sqlite3.Connection,
        item: sqlite3.Row,
        actor: HubUser,
        roles: dict[str, str],
    ) -> dict:
        stages = _stages(db, item["work_id"])
        is_release = item["kind"] == "delivery"
        finished = is_release and stages["production"]["state"] == "done"
        approval = stages.get("release_approval")
        current_approval = bool(
            approval is not None
            and approval["state"] == "done"
            and self._review_matches(db, item, stages, approval["completed_by"])
        )
        leader = "leader" in roles
        views = []
        for key, stage in stages.items():
            state = stage["state"]
            assigned = stage["assignee_id"] == actor.user_id and stage["role"] in roles
            ready = _prerequisites(stage, stages)
            actions = []
            if not finished:
                if state != "done" and (
                    leader or (stage["assignee_id"] is None and stage["role"] in roles)
                ):
                    actions.append("assign")
                if (leader or assigned) and state != "waiting":
                    actions.append(
                        "reopen_approval"
                        if leader and key == "release_approval" and state == "done"
                        else "rework"
                    )
                if assigned and ready:
                    recording_allowed = key != "production" or current_approval
                    if state in ("waiting", "blocked") and recording_allowed:
                        actions.append("start")
                    if state == "active":
                        actions.append("block")
                        if recording_allowed:
                            actions.append("complete")
            views.append(
                {
                    "key": key,
                    "role": stage["role"],
                    "assignee_id": stage["assignee_id"],
                    "state": state,
                    "ready": ready,
                    "requires": json.loads(stage["requires_json"]),
                    "completed_by": stage["completed_by"],
                    "result": _result(stage) or None,
                    "evidence_fields": _evidence_fields(item["kind"], key),
                    "gitlab_evidence_mode": self._gitlab_evidence_mode(item, key),
                    "actions": actions,
                }
            )
        return {
            **dict(item),
            "stages": views,
            "team": _team(db, item["project_id"])["members"],
            "release": self._release_evidence(item, stages) if is_release else None,
            "approval_needs_review": bool(
                approval is not None
                and approval["state"] == "done"
                and not current_approval
                and not finished
            ),
        }

    def detail(self, project: str, work: str, actor: HubUser) -> dict:
        with self._connect() as db:
            db.execute("BEGIN")
            roles = self._require_roles(db, project, actor)
            return self._detail(db, self._work(db, project, work), actor, roles)

    def activity(
        self,
        project: str,
        work: str,
        actor: HubUser,
        before: int | None,
        after: int | None = None,
    ) -> dict:
        with self._connect() as db:
            db.execute("BEGIN")
            self._require_roles(db, project, actor)
            self._work(db, project, work)
            query = (
                "SELECT e.revision, e.kind, e.actor_id, e.actor_name, e.stage_key, e.reply_to, e.text, "
                "e.detail_json, e.created_at, f.filename, length(f.content) AS size "
                "FROM hub_delivery_events AS e LEFT JOIN hub_delivery_group_files AS f USING(work_id, revision) "
                "WHERE e.work_id = ? "
            )
            if after is not None:
                rows = db.execute(
                    query + "AND e.revision > ? ORDER BY e.revision ASC LIMIT 41",
                    (work, after),
                ).fetchall()
            else:
                rows = db.execute(
                    query + "AND e.revision < ? ORDER BY e.revision DESC LIMIT 41"
                    if before is not None
                    else query + "ORDER BY e.revision DESC LIMIT 41",
                    (work, before) if before is not None else (work,),
                ).fetchall()
            entries = []
            for row in rows[:40]:
                value = dict(row)
                value["detail"] = json.loads(value.pop("detail_json"))
                value["detail"].pop("request_hash", None)
                value["detail"].pop("request_id", None)
                filename, size = value.pop("filename"), value.pop("size")
                if filename is not None:
                    value["attachment"] = {"name": filename, "size": size}
                entries.append(value)
            return {
                "items": entries,
                "next_before": entries[-1]["revision"]
                if after is None and len(rows) > 40
                else None,
                "more_after": after is not None and len(rows) > 40,
            }

    @staticmethod
    def _event(
        db: sqlite3.Connection,
        item: sqlite3.Row,
        actor: HubUser | None,
        kind: str,
        *,
        stage: str | None = None,
        text: str | None = None,
        detail: dict | None = None,
        reply_to: int | None = None,
        change_work: bool = False,
    ) -> int:
        # Callers already hold the SQLite write transaction. Chat and workflow
        # share a history cursor, while only stage changes advance the task version.
        now = utc_now()
        work_id = item["work_id"]
        if change_work:
            db.execute(
                "UPDATE hub_delivery_work SET revision = revision + 1, updated_at = ? WHERE work_id = ?",
                (now, work_id),
            )
        row = db.execute(
            "INSERT INTO hub_delivery_events(work_id, revision, kind, actor_id, actor_name, stage_key, "
            "reply_to, text, detail_json, created_at) VALUES (?, "
            "(SELECT COALESCE(MAX(revision), 0) + 1 FROM hub_delivery_events WHERE work_id = ?), "
            "?, ?, ?, ?, ?, ?, ?, ?) RETURNING revision",
            (
                work_id,
                work_id,
                kind,
                actor.user_id if actor is not None else GROUP_BOT_ID,
                actor.username if actor is not None else "Task Bot",
                stage,
                reply_to,
                text,
                json.dumps(detail or {}, ensure_ascii=False),
                now,
            ),
        ).fetchone()
        return row["revision"]

    def create(self, project: str, body: WorkCreate, actor: HubUser) -> dict:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            roles = self._require_roles(db, project, actor)
            workflow = WORKFLOWS[body.kind]
            if not workflow.starters.intersection(roles):
                raise HTTPException(403, "Your project role cannot start this work")
            key = body.request_id or uuid4().hex
            existing = db.execute(
                "SELECT * FROM hub_delivery_work WHERE work_id = ?", (key,)
            ).fetchone()
            identity = (
                project,
                body.kind,
                body.title,
                body.brief,
                body.repository,
                body.target,
                actor.user_id,
            )
            if existing is not None:
                if (
                    tuple(
                        existing[field]
                        for field in (
                            "project_id",
                            "kind",
                            "title",
                            "brief",
                            "repository",
                            "target",
                            "created_by",
                        )
                    )
                    != identity
                ):
                    raise HTTPException(
                        409, "Delivery request ID has already been used"
                    )
                return self._detail(db, existing, actor, roles)
            now = utc_now()
            db.execute(
                "INSERT INTO hub_delivery_work(work_id, project_id, kind, title, brief, repository, target, "
                "created_by, revision, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
                (key, *identity, now, now),
            )
            db.executemany(
                "INSERT INTO hub_delivery_stages(work_id, stage_key, position, role, requires_json, state) "
                "VALUES (?, ?, ?, ?, ?, 'waiting')",
                [
                    (
                        key,
                        stage.key,
                        index,
                        stage.role,
                        json.dumps(stage.requires),
                    )
                    for index, stage in enumerate(workflow.stages)
                ],
            )
            db.execute(
                "INSERT INTO hub_delivery_events(work_id, revision, kind, actor_id, actor_name, detail_json, created_at) "
                "VALUES (?, 1, 'created', ?, ?, '{}', ?)",
                (key, actor.user_id, actor.username, now),
            )
            return self._detail(db, self._work(db, project, key), actor, roles)

    @staticmethod
    def _ready(
        item: sqlite3.Row, stage: sqlite3.Row, stages: dict[str, sqlite3.Row]
    ) -> None:
        if item["kind"] == "delivery" and stages["production"]["state"] == "done":
            raise HTTPException(409, "This release work is complete")
        if not _prerequisites(stage, stages):
            raise HTTPException(409, "Complete the prerequisite stages first")

    @staticmethod
    def _release_evidence(item: sqlite3.Row, stages: dict[str, sqlite3.Row]) -> dict:
        package = _result(stages["package"])
        release = {
            "repository": item["repository"],
            "target": item["target"],
            "commit": package.get("commit"),
            "sha256": package.get("sha256"),
            "package_reference": package.get("reference"),
            "backup_reference": _result(stages["backup"]).get("reference"),
            "test_report": _result(stages["test_report"]).get("reference"),
            "test_environment": _result(stages["test_environment"]).get("target"),
            "executor_id": stages["production"]["assignee_id"],
        }
        for key, field in (
            ("unit_tests", "unit_tests_reference"),
            ("test_environment", "test_deployment_reference"),
        ):
            evidence = _result(stages[key])
            if evidence.get("gitlab"):
                release[field] = evidence["reference"]
        return release

    def _review_matches(
        self,
        db: sqlite3.Connection,
        item: sqlite3.Row,
        stages: dict[str, sqlite3.Row],
        reviewer: str | None,
    ) -> bool:
        approval = stages["release_approval"]
        if (
            reviewer is None
            or reviewer != approval["completed_by"]
            or reviewer == stages["production"]["assignee_id"]
        ):
            return False
        grant = db.execute(
            "SELECT r.grant_id, u.token_version, p.policy_epoch FROM hub_delivery_roles AS r "
            "JOIN hub_users AS u ON u.user_id = r.owner_user_id "
            "JOIN hub_enterprise_projects AS p ON p.project_id = r.project_id "
            "WHERE r.project_id = ? AND r.owner_user_id = ? AND r.role = 'leader' "
            "AND u.disabled = 0 AND u.deleted_at IS NULL",
            (item["project_id"], reviewer),
        ).fetchone()
        evidence = _result(approval)
        return bool(
            grant is not None
            and f"{grant['grant_id']}:{grant['token_version']}"
            == approval["completed_grant"]
            and evidence.get("project_policy") == grant["policy_epoch"]
            and evidence.get("release") == self._release_evidence(item, stages)
        )

    def _approver(
        self, project: str, work: str, body: StageChange, actor: HubUser
    ) -> str:
        with self._connect() as db:
            db.execute("BEGIN")
            roles = self._require_roles(db, project, actor)
            item = self._work(db, project, work)
            if item["kind"] != "delivery":
                raise HTTPException(404, "Delivery stage unavailable")
            if item["revision"] != body.revision:
                raise HTTPException(
                    409, "Delivery progress changed. Refresh and try again."
                )
            stages = _stages(db, work)
            production = stages["production"]
            if "engineering" not in roles or production["assignee_id"] != actor.user_id:
                raise HTTPException(
                    403,
                    "Only the assigned engineer can record production delivery",
                )
            self._ready(item, production, stages)
            reviewer = stages["release_approval"]["completed_by"]
        if (
            reviewer == actor.user_id
            or reviewer is None
            or self.auth.current_workload_user(reviewer) is None
        ):
            raise HTTPException(
                409, "A current independent release approval is required"
            )
        return reviewer

    def change(
        self,
        project: str,
        work: str,
        key: str,
        body: StageChange,
        actor: HubUser,
    ) -> dict:
        reviewer = None
        if key == "production" and body.action in ("start", "complete"):
            reviewer = self._approver(project, work, body, actor)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            roles = self._require_roles(db, project, actor)
            item = self._work(db, project, work)
            if item["revision"] != body.revision:
                raise HTTPException(
                    409, "Delivery progress changed. Refresh and try again."
                )
            stages = _stages(db, work)
            stage = stages.get(key)
            if stage is None:
                raise HTTPException(404, "Delivery stage unavailable")
            if item["kind"] == "delivery" and stages["production"]["state"] == "done":
                raise HTTPException(409, "This release work is complete")
            role = stage["role"]
            assigned = stage["assignee_id"] == actor.user_id and role in roles
            event: dict = {}
            text = body.result.summary if body.result is not None else None
            if body.action == "assign":
                if "leader" not in roles and not (
                    body.assignee_id == actor.user_id
                    and role in roles
                    and stage["assignee_id"] is None
                ):
                    raise HTTPException(
                        403,
                        "Assign this stage as a project leader or claim it in your role",
                    )
                if stage["state"] == "done":
                    raise HTTPException(
                        409, "Reopen a completed stage before reassigning it"
                    )
                if body.assignee_id is not None and role not in _roles(
                    db, project, body.assignee_id
                ):
                    raise HTTPException(
                        422, "The assignee needs the stage's project role"
                    )
                if body.assignee_id == stage["assignee_id"]:
                    return self._detail(db, item, actor, roles)
                if (
                    key == "production"
                    and stages["release_approval"]["state"] == "done"
                ):
                    event["reset"] = _reset_stages(db, stages, "release_approval")
                db.execute(
                    "UPDATE hub_delivery_stages SET assignee_id = ?, state = 'waiting', result_json = NULL "
                    "WHERE work_id = ? AND stage_key = ?",
                    (body.assignee_id, work, key),
                )
                event["assignee_id"] = body.assignee_id
            elif body.action in ("rework", "reopen_approval"):
                if "leader" not in roles and not assigned:
                    raise HTTPException(
                        403,
                        "Only a project leader or the current assignee can reopen a stage",
                    )
                if body.action == "reopen_approval" and (
                    key != "release_approval"
                    or "leader" not in roles
                    or stage["state"] != "done"
                ):
                    raise HTTPException(409, "Select a completed release approval")
                if stage["state"] == "waiting":
                    raise HTTPException(409, "This stage is already waiting")
                first = (
                    "implementation"
                    if key in ("baseline", "test_report") and item["kind"] == "delivery"
                    else key
                )
                event["reset"] = _reset_stages(db, stages, first)
            else:
                if not assigned:
                    raise HTTPException(
                        403,
                        "Only the assigned project employee can update this stage",
                    )
                self._ready(item, stage, stages)
                if key == "production" and body.action in (
                    "start",
                    "complete",
                ):
                    if not self._review_matches(db, item, stages, reviewer):
                        raise HTTPException(
                            409,
                            "The original release approval is no longer valid",
                        )
                if body.action == "start":
                    if stage["state"] not in ("waiting", "blocked"):
                        raise HTTPException(409, "This stage cannot start again")
                    db.execute(
                        "UPDATE hub_delivery_stages SET state = 'active' WHERE work_id = ? AND stage_key = ?",
                        (work, key),
                    )
                elif stage["state"] != "active":
                    raise HTTPException(
                        409, "Start the stage before recording its result"
                    )
                elif body.action == "block":
                    db.execute(
                        "UPDATE hub_delivery_stages SET state = 'blocked', result_json = ? WHERE work_id = ? AND stage_key = ?",
                        (
                            json.dumps({"summary": text}, ensure_ascii=False),
                            work,
                            key,
                        ),
                    )
                else:
                    result = body.result
                    assert (
                        result is not None
                    )  # StageChange requires a result for completion.
                    receipt = None
                    if body.gitlab_run_id is not None:
                        result, receipt = self._gitlab_result(
                            db, item, key, actor, body.gitlab_run_id, result.summary
                        )
                    event = self._validate_result(db, item, stages, key, result, actor)
                    if receipt is not None:
                        event["gitlab"] = receipt
                    grant = roles[role]
                    if key == "release_approval":
                        grant = f"{grant}:{actor.token_version}"
                    db.execute(
                        "UPDATE hub_delivery_stages SET state = 'done', completed_by = ?, completed_grant = ?, "
                        "result_json = ? WHERE work_id = ? AND stage_key = ?",
                        (
                            actor.user_id,
                            grant,
                            json.dumps(event, ensure_ascii=False),
                            work,
                            key,
                        ),
                    )
            self._event(
                db,
                item,
                actor,
                body.action,
                stage=key,
                text=text,
                detail=event,
                change_work=True,
            )
            return self._detail(db, self._work(db, project, work), actor, roles)

    def _gitlab_evidence_mode(self, item: sqlite3.Row, key: str) -> str | None:
        if self.gitlab_execution and item["kind"] == "delivery":
            return GITLAB_EVIDENCE_MODES.get(key)
        return None

    def _gitlab_result(
        self,
        db: sqlite3.Connection,
        item: sqlite3.Row,
        key: str,
        actor: HubUser,
        run_id: str,
        summary: str,
    ) -> tuple[StageResult, dict]:
        mode = self._gitlab_evidence_mode(item, key)
        if mode is None:
            raise HTTPException(422, "This stage does not accept GitLab receipts")
        run = db.execute(
            "SELECT t.asset_id, t.repository_path, t.approval_id, t.evidence_json, t.updated_at "
            "FROM hub_delivery_test_runs AS t JOIN hub_delivery_subtasks AS s USING(subtask_id) "
            "WHERE t.run_id = ? AND s.work_id = ? AND t.mode = ? AND t.state = 'succeeded' "
            "AND t.repository_path IS NOT NULL AND t.approval_id IS NOT NULL",
            (run_id, item["work_id"], mode),
        ).fetchone()
        if run is None or item["repository"] not in (
            run["asset_id"],
            run["repository_path"],
        ):
            raise HTTPException(
                409, "Select a successful GitLab receipt for this task and stage"
            )
        grant = self.projects._grant(
            self.projects._visible(db, actor.user_id, item["project_id"])
        )
        if not grant.resources.allows("gitlab", run["asset_id"]):
            raise HTTPException(
                403, "This task no longer grants access to the GitLab repository"
            )

        evidence = json.loads(run["evidence_json"])
        commit = evidence["commit"]
        pipeline = evidence.get("pipeline_id")
        repository = run["repository_path"]
        route = f"-/pipelines/{pipeline}" if mode == "verify" else f"-/commit/{commit}"
        reference = f"{repository}/{route}"
        if self.gitlab_browse_url:
            reference = f"{self.gitlab_browse_url.rstrip('/')}/{reference}"
        return StageResult(
            summary=summary,
            reference=reference,
            commit=commit,
            target=evidence["environment"] if key == "test_environment" else None,
        ), {
            "run_id": run_id,
            "asset_id": run["asset_id"],
            "approval_id": run["approval_id"],
            "branch": evidence["branch"],
            "pipeline_id": pipeline,
            "verified_at": run["updated_at"],
        }

    def _validate_result(
        self,
        db: sqlite3.Connection,
        item: sqlite3.Row,
        stages: dict[str, sqlite3.Row],
        key: str,
        result: StageResult,
        actor: HubUser,
    ) -> dict:
        if key in REFERENCE_STAGES and result.reference is None:
            raise HTTPException(
                422, "Record the test, artifact, backup or source reference"
            )
        value = result.model_dump(exclude_none=True)
        if item["kind"] != "delivery":
            return value
        if (
            key in ("baseline", "test_report")
            and stages["implementation"]["completed_by"] == actor.user_id
        ):
            raise HTTPException(
                403, "An independent QA employee must record acceptance"
            )
        if key in COMMIT_STAGES and result.commit is None:
            raise HTTPException(422, "Record the full source commit")
        if key in COMMIT_STAGES - {"implementation"} and result.commit != _result(
            stages["implementation"]
        ).get("commit"):
            raise HTTPException(
                409, "Use the same source commit as the implementation stage"
            )
        if key == "test_environment" and (
            result.target is None or result.target == item["target"]
        ):
            raise HTTPException(
                422,
                "Record a test environment distinct from the production target",
            )
        if key == "package" and result.sha256 is None:
            raise HTTPException(422, "Record the production package SHA-256")
        if key in ("backup", "production") and result.target != item["target"]:
            raise HTTPException(422, "Use this work item's production target")
        if key == "release_approval":
            executor = stages["production"]["assignee_id"]
            if executor is None or "engineering" not in _roles(
                db, item["project_id"], executor
            ):
                raise HTTPException(
                    409, "Assign the production engineer before approving"
                )
            if actor.user_id in (
                executor,
                stages["implementation"]["completed_by"],
                stages["package"]["completed_by"],
            ):
                raise HTTPException(
                    403,
                    "The release requires an approver independent of development, packaging and deployment",
                )
            project = self.projects._visible(db, actor.user_id, item["project_id"])
            resources = self.projects._grant(project).resources
            for stage_key in GITLAB_EVIDENCE_MODES:
                receipt = _result(stages[stage_key]).get("gitlab")
                if receipt and not resources.allows("gitlab", receipt["asset_id"]):
                    raise HTTPException(
                        403, "A linked GitLab receipt is outside the current project scope"
                    )
            value = {
                "summary": result.summary,
                "release": self._release_evidence(item, stages),
                "project_policy": project["policy_epoch"],
            }
        if key == "production" and result.sha256 != _result(stages["package"]).get(
            "sha256"
        ):
            raise HTTPException(
                409,
                "Use the package checksum recorded in the approved release",
            )
        return value
