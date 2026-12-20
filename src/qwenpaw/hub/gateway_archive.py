"""Read-only retirement archive keyed to the original gateway and owner."""

import json
from pathlib import Path
from typing import Annotated, Literal

from cryptography.fernet import Fernet
from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Path as RoutePath,
    Query,
    Response,
)
from pydantic import BaseModel, ConfigDict, StringConstraints
from starlette.concurrency import run_in_threadpool

from .auth import HubUser
from .database import connect_hub_database, utc_now

ARCHIVE_CIPHER = "QWENPAW_HUB_GATEWAY_ARCHIVE_CIPHER"
ArchiveService = Literal["oa", "gitlab"]
Outcome = Literal["APPLIED", "NOT_APPLIED"]
_BATCH = 10

_IDENTITY = "service = ? AND service_scope = ? AND owner_user_id = ? AND request_key = ?"


class ArchiveReview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    outcome: Outcome
    evidence_reference: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=240),
    ]


class LegacyArchives:
    def __init__(
        self,
        database: Path,
        cipher: Fernet,
        issuer: str,
        instance: str,
        endpoints: dict[str, str],
        project_scope: str | None,
    ):
        self.database = database
        self.cipher = cipher
        self.endpoints = endpoints
        self.scopes = {
            service: f"{issuer}\n{instance}\n{endpoint}"
            for service, endpoint in endpoints.items()
        }
        self.project_scope = project_scope

    def _source(self, service: ArchiveService) -> tuple[str, tuple]:
        if service == "oa":
            return (
                "SELECT sequence, owner_user_id, request_key, order_id AS asset "
                "FROM hub_oa_requests WHERE service_scope = ?",
                (self.scopes[service],),
            )
        return (
            "SELECT t.rowid AS sequence, s.requested_by AS owner_user_id, "
            "t.run_id AS request_key, t.asset_id AS asset FROM hub_delivery_test_runs t "
            "JOIN hub_delivery_subtasks s USING(subtask_id) JOIN hub_delivery_work w USING(work_id) "
            "JOIN hub_enterprise_projects p USING(project_id) "
            "WHERE p.connection_scope = ? AND (t.legacy_endpoint = ? "
            "OR (t.legacy_endpoint IS NULL AND t.eac_endpoint IS NULL))",
            (self.project_scope, self.endpoints[service]),
        )

    def _joined(self, service: ArchiveService) -> tuple[str, tuple]:
        source, params = self._source(service)
        return (
            f" FROM ({source}) orig LEFT JOIN hub_gateway_archive a "
            "ON a.service = ? AND a.service_scope = ? "
            "AND a.owner_user_id = orig.owner_user_id AND a.request_key = orig.request_key ",
            (*params, service, self.scopes[service]),
        )

    def _identity(
        self, service: ArchiveService, owner: str, key: str
    ) -> tuple:
        return service, self.scopes[service], owner, key

    def _open(self, row) -> dict:
        record = dict(row)
        identity = self._identity(
            record["service"], record["owner_user_id"], record["request_key"]
        )
        data = json.loads(self.cipher.decrypt(record.pop("snapshot")))
        if data["identity"] != list(identity):
            raise ValueError("Gateway archive identity mismatch")
        return {**record, **data["data"]}

    def get(
        self, service: ArchiveService, owner: str, key: str
    ) -> dict | None:
        if service not in self.scopes:
            return None
        with connect_hub_database(self.database) as db:
            row = db.execute(
                f"SELECT * FROM hub_gateway_archive WHERE {_IDENTITY} AND sealed_at IS NOT NULL",
                self._identity(service, owner, key),
            ).fetchone()
        return self._open(row) if row is not None else None

    def save(
        self, service: ArchiveService, row, data: dict, needs_review: bool
    ) -> None:
        identity = self._identity(
            service, row["owner_user_id"], row["request_key"]
        )
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute(
                f"SELECT * FROM hub_gateway_archive WHERE {_IDENTITY}", identity,
            ).fetchone()
            if previous is not None:
                if previous["sealed_at"] or (not previous["needs_review"] and needs_review):
                    return
                saved = self._open(previous)
                old_approval, new_approval = saved["approval"], data["approval"]
                if old_approval.get("id") and old_approval["id"] != new_approval.get("id"):
                    return
                data = dict(data)
                if not previous["needs_review"]:
                    data["approval"] = old_approval
                if "events" in saved and "events" not in data:
                    data["events"] = saved["events"]
            snapshot = self.cipher.encrypt(
                json.dumps({"identity": identity, "data": data}).encode()
            )
            db.execute(
                "INSERT INTO hub_gateway_archive "
                "(service, service_scope, owner_user_id, request_key, snapshot, captured_at, needs_review) "
                "VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(service, service_scope, owner_user_id, request_key) DO UPDATE SET "
                "snapshot = excluded.snapshot, captured_at = excluded.captured_at, needs_review = excluded.needs_review",
                (*identity, snapshot, utc_now(), needs_review),
            )

    def candidates(self, service: ArchiveService, after: int) -> list:
        joined, params = self._joined(service)
        with connect_hub_database(self.database) as db:
            return db.execute(
                "SELECT orig.*"
                + joined
                + "WHERE orig.sequence > ? AND a.sealed_at IS NULL "
                "ORDER BY orig.sequence LIMIT ?",
                (*params, after, _BATCH + 1),
            ).fetchall()

    def inventory(
        self, service: ArchiveService, after: int, review_only: bool
    ) -> dict:
        joined, params = self._joined(service)
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN")
            totals = db.execute(
                "SELECT COUNT(*) AS total, COUNT(a.snapshot) AS captured, COUNT(a.sealed_at) AS sealed, "
                "COUNT(CASE WHEN a.needs_review = 1 AND a.outcome IS NULL THEN 1 END) AS pending_review"
                + joined,
                params,
            ).fetchone()
            rows = db.execute(
                "SELECT orig.*,a.service,a.snapshot,a.captured_at,a.sealed_at,a.needs_review,"
                "a.outcome,a.evidence_reference,a.reviewed_at"
                + joined
                + "WHERE orig.sequence > ? "
                "AND (? = 0 OR (a.needs_review = 1 AND a.outcome IS NULL)) "
                "ORDER BY orig.sequence LIMIT 26",
                (*params, after, review_only),
            ).fetchall()
        items = []
        for row in rows[:25]:
            item = dict(row)
            if item["snapshot"] is not None:
                item.update(
                    self._open({**item, "service_scope": self.scopes[service]})
                )
            item.pop("snapshot", None)
            item.pop("service_scope", None)
            item.pop("events", None)
            item.pop("evidence", None)
            items.append(item)
        return {
            **dict(totals),
            "items": items,
            "next_cursor": rows[24]["sequence"] if len(rows) > 25 else None,
        }

    def seal(self) -> None:
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN IMMEDIATE")
            for service in self.scopes:
                joined, params = self._joined(service)
                if db.execute(
                    "SELECT 1" + joined + "WHERE a.snapshot IS NULL LIMIT 1",
                    params,
                ).fetchone():
                    raise RuntimeError(
                        f"Collect the legacy {service} archive before enabling legacy_offline"
                    )
                source, source_params = self._source(service)
                db.execute(
                    "UPDATE hub_gateway_archive AS a SET sealed_at = ? "
                    "WHERE service = ? AND service_scope = ? AND sealed_at IS NULL AND EXISTS "
                    f"(SELECT 1 FROM ({source}) orig WHERE orig.owner_user_id = a.owner_user_id "
                    "AND orig.request_key = a.request_key)",
                    (utc_now(), service, self.scopes[service], *source_params),
                )
            if "gitlab" in self.scopes:
                source, params = self._source("gitlab")
                db.execute(
                    "UPDATE hub_delivery_test_runs SET observe_only = 1, "
                    "legacy_endpoint = coalesce(legacy_endpoint, ?), next_check = 0 "
                    f"WHERE eac_endpoint IS NULL AND run_id IN (SELECT request_key FROM ({source}))",
                    (self.endpoints["gitlab"], *params),
                )

    def review(
        self,
        service: ArchiveService,
        sequence: int,
        body: ArchiveReview,
        actor: HubUser,
        publish=None,
    ) -> dict:
        source, params = self._source(service)
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN IMMEDIATE")
            original = db.execute(
                f"SELECT * FROM ({source}) WHERE sequence = ?",
                (*params, sequence),
            ).fetchone()
            if original is None:
                raise HTTPException(404, "Original approval unavailable")
            identity = self._identity(
                service, original["owner_user_id"], original["request_key"]
            )
            record = db.execute(
                "UPDATE hub_gateway_archive SET outcome = ?, evidence_reference = ?, reviewed_by = ?, reviewed_at = ? "
                f"WHERE {_IDENTITY} AND sealed_at IS NOT NULL AND needs_review = 1 AND outcome IS NULL RETURNING *",
                (
                    body.outcome,
                    body.evidence_reference,
                    actor.user_id,
                    utc_now(),
                    *identity,
                ),
            ).fetchone()
            if record is None:
                current = db.execute(
                    f"SELECT outcome, evidence_reference, reviewed_at FROM hub_gateway_archive WHERE {_IDENTITY}",
                    identity,
                ).fetchone()
                if current is not None and (
                    current["outcome"],
                    current["evidence_reference"],
                ) == (
                    body.outcome,
                    body.evidence_reference,
                ):
                    return dict(current)
                raise HTTPException(
                    409, "Only unresolved sealed approvals may be reconciled"
                )
            if publish is not None:
                publish(db, record["request_key"], body.outcome)
            return {
                name: record[name]
                for name in ("outcome", "evidence_reference", "reviewed_at")
            }


def legacy_archive_router(
    archives: LegacyArchives, require_admin, capture, publish_gitlab
) -> APIRouter:
    router = APIRouter(prefix="/api/hub/admin/enterprise/legacy-archive")

    def require_service(service: ArchiveService) -> None:
        if service not in archives.scopes:
            raise HTTPException(
                404, "Legacy archive is not configured for this service"
            )

    @router.get("/{service}")
    def inventory(
        service: ArchiveService,
        response: Response,
        after: Annotated[int, Query(ge=0)] = 0,
        review_only: bool = False,
        actor: HubUser = Depends(require_admin),
    ):
        require_service(service)
        response.headers["Cache-Control"] = "private, no-store"
        return archives.inventory(service, after, review_only)

    @router.post("/{service}/collect")
    async def collect(
        service: ArchiveService,
        after: Annotated[int, Query(ge=0)] = 0,
        actor: HubUser = Depends(require_admin),
    ):
        require_service(service)
        rows = await run_in_threadpool(archives.candidates, service, after)
        for row in rows[:_BATCH]:
            data, needs_review = await capture(service, row)
            await run_in_threadpool(
                archives.save, service, row, data, needs_review
            )
        return {
            "processed": min(_BATCH, len(rows)),
            "next_cursor": rows[_BATCH - 1]["sequence"]
            if len(rows) > _BATCH
            else None,
        }

    @router.post("/{service}/{sequence}/reconcile")
    def reconcile(
        service: ArchiveService,
        sequence: Annotated[int, RoutePath(gt=0)],
        body: ArchiveReview,
        actor: HubUser = Depends(require_admin),
    ):
        require_service(service)
        return archives.review(
            service,
            sequence,
            body,
            actor,
            publish_gitlab if service == "gitlab" else None,
        )

    return router
