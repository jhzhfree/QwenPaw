# -*- coding: utf-8 -*-
"""Lightweight operational telemetry for QwenPaw Hub."""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from pathlib import Path
from typing import Any

import psutil

from .database import (
    connect_hub_database,
    initialize_hub_database,
    utc_now,
)


class HubOperationsStore:
    """Persist audit events and collect inexpensive host metrics."""

    def __init__(self, database_path: Path, data_root: Path) -> None:
        self.database_path = database_path
        self.data_root = data_root
        initialize_hub_database(database_path)

    def _connect(self) -> sqlite3.Connection:
        return connect_hub_database(self.database_path)

    def record(
        self,
        *,
        actor_user_id: str,
        actor_username: str,
        action: str,
        resource_type: str,
        resource_id: str,
        outcome: str = "success",
        detail: dict[str, Any] | None = None,
        request_id: str | None = None,
        correlation_id: str | None = None,
        remote_address: str | None = None,
    ) -> None:
        """Append one sanitized Hub management event."""
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO hub_audit_events(
                    event_id, actor_user_id, actor_username, action,
                    resource_type, resource_id, outcome, request_id,
                    correlation_id, remote_address, detail_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    uuid.uuid4().hex,
                    actor_user_id,
                    actor_username,
                    action,
                    resource_type,
                    resource_id,
                    outcome,
                    request_id,
                    correlation_id,
                    remote_address,
                    json.dumps(
                        detail or {},
                        ensure_ascii=False,
                        sort_keys=True,
                    ),
                    utc_now(),
                ),
            )

    def list_events(
        self,
        *,
        page: int,
        page_size: int,
        query: str | None = None,
        action: str | None = None,
        outcome: str | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        """Return one filtered audit page without secret data."""
        clauses: list[str] = []
        parameters: list[object] = []
        if query:
            clauses.append(
                "(actor_username LIKE ? OR resource_id LIKE ?)",
            )
            pattern = f"%{query}%"
            parameters.extend([pattern, pattern])
        if action:
            clauses.append("action = ?")
            parameters.append(action)
        if outcome:
            clauses.append("outcome = ?")
            parameters.append(outcome)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as connection:
            total_row = connection.execute(
                "SELECT COUNT(*) AS count FROM hub_audit_events" f"{where}",
                parameters,
            ).fetchone()
            rows = connection.execute(
                "SELECT * FROM hub_audit_events"
                f"{where} ORDER BY created_at DESC LIMIT ? OFFSET ?",
                (*parameters, page_size, (page - 1) * page_size),
            ).fetchall()
        return [self._event_from_row(row) for row in rows], int(
            total_row["count"],
        )

    def host_metrics(self) -> dict[str, float | int | str]:
        """Collect capacity for the filesystem containing Hub user data."""
        memory = psutil.virtual_memory()
        data_path = self.data_root.resolve()
        disk = psutil.disk_usage(str(data_path))
        return {
            "cpu_percent": round(float(psutil.cpu_percent()), 1),
            "memory_percent": round(float(memory.percent), 1),
            "memory_used": memory.used,
            "memory_total": memory.total,
            "memory_available": memory.available,
            "disk_percent": round(float(disk.percent), 1),
            "disk_used": disk.used,
            "disk_total": disk.total,
            "disk_free": disk.free,
            "disk_path": str(data_path),
        }

    def recent_enterprise_queries(self, actor_user_id: str) -> list[dict]:
        """Return the latest authenticated query receipts for one owner."""
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT resource_id, created_at, detail_json
                FROM hub_audit_events
                WHERE actor_user_id = ? AND resource_type = 'enterprise_query'
                  AND action = 'enterprise.query'
                ORDER BY created_at DESC, event_id DESC LIMIT 20
                """,
                (actor_user_id,),
            ).fetchall()
        return [
            self._enterprise_query_summary(row)
            for row in rows
            if re.fullmatch(r"[0-9a-f]{32}", row["resource_id"])
        ]

    def enterprise_query_receipt(
        self,
        actor_user_id: str,
        query_id: str,
    ) -> dict | None:
        """Project an owned query and its reads onto safe receipt fields."""
        with self._connect() as connection:
            summary = connection.execute(
                """
                SELECT resource_id, created_at, detail_json
                FROM hub_audit_events
                WHERE actor_user_id = ? AND resource_type = 'enterprise_query'
                  AND resource_id = ? AND action = 'enterprise.query'
                ORDER BY created_at DESC, event_id DESC LIMIT 1
                """,
                (actor_user_id, query_id),
            ).fetchone()
            if summary is None:
                return None
            rows = connection.execute(
                """
                SELECT detail_json FROM hub_audit_events
                WHERE actor_user_id = ? AND resource_type = 'enterprise_query'
                  AND resource_id = ? AND action = 'enterprise.read'
                ORDER BY created_at, event_id LIMIT 20
                """,
                (actor_user_id, query_id),
            ).fetchall()
        reads = []
        for row in rows:
            detail = json.loads(row["detail_json"])
            service = detail.get("service")
            status = detail.get("status")
            if (
                service in ("knowledge", "jira", "oa")
                and type(status) is int
                and 100 <= status <= 599
            ):
                reads.append({"service": service, "status": status})
        return {**self._enterprise_query_summary(summary), "reads": reads}

    @staticmethod
    def _enterprise_query_summary(row: sqlite3.Row) -> dict:
        status = json.loads(row["detail_json"]).get("status")
        return {
            "query_id": row["resource_id"],
            "created_at": row["created_at"],
            "status": (
                status
                if type(status) is int and 100 <= status <= 599
                else None
            ),
        }

    @staticmethod
    def _event_from_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "event_id": str(row["event_id"]),
            "actor_user_id": str(row["actor_user_id"]),
            "actor_username": str(row["actor_username"]),
            "action": str(row["action"]),
            "resource_type": str(row["resource_type"]),
            "resource_id": str(row["resource_id"]),
            "outcome": str(row["outcome"]),
            "request_id": row["request_id"],
            "correlation_id": row["correlation_id"],
            "remote_address": row["remote_address"],
            "detail": json.loads(str(row["detail_json"])),
            "created_at": str(row["created_at"]),
        }
