# -*- coding: utf-8 -*-
"""Lightweight operational telemetry for QwenPaw Hub."""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from contextlib import nullcontext
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import psutil

from ..enterprise_chat import QUERY_ID_PATTERN, QUERY_PHASES
from .database import (
    connect_hub_database,
    initialize_hub_database,
    utc_now,
)
from .query_telemetry import CONSOLE_QUERY_SOURCES

_QUERY_SOURCE = "json_extract(q.detail_json, '$.source')"
_QUERY_STATUS = "json_extract(q.detail_json, '$.status')"
_READ_MATCH = """
    r.actor_user_id = q.actor_user_id AND r.resource_id = q.resource_id
    AND r.resource_type = 'enterprise_query' AND r.action = 'enterprise.read'
    AND json_extract(r.detail_json, '$.service') IN ('knowledge', 'jira', 'oa', 'gitlab')
    AND json_type(r.detail_json, '$.status') = 'integer'
"""
_READ_FAILURE = "json_extract(r.detail_json, '$.status') BETWEEN 400 AND 599"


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
        connection: sqlite3.Connection | None = None,
    ) -> None:
        """Append one sanitized Hub management event."""
        context = self._connect() if connection is None else nullcontext(connection)
        with context as transaction:
            transaction.execute(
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

    def recent_enterprise_queries(
        self,
        actor_user_id: str,
        source: str | None = None,
    ) -> list[dict]:
        """Return the latest authenticated query receipts for one owner."""
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT resource_id, created_at, detail_json
                FROM hub_audit_events
                WHERE actor_user_id = ? AND resource_type = 'enterprise_query'
                  AND action = 'enterprise.query'
                  AND (? IS NULL OR json_extract(detail_json, '$.source') = ?)
                ORDER BY created_at DESC, event_id DESC LIMIT 20
                """,
                (actor_user_id, source, source),
            ).fetchall()
        return [
            self._enterprise_query_summary(row)
            for row in rows
            if re.fullmatch(QUERY_ID_PATTERN, row["resource_id"])
        ]

    def enterprise_query_receipt(
        self,
        actor_user_id: str,
        query_id: str,
    ) -> dict | None:
        """Project an owned query and its reads onto safe receipt fields."""
        result = self._enterprise_query_rows(query_id, actor_user_id)
        if result is None:
            return None
        return self._enterprise_receipt(*result)

    def enterprise_receipt_batch(
        self,
        actor_user_id: str,
        query_ids: list[str],
    ) -> list[dict] | None:
        """Read only complete, fully owned batches from one SQLite snapshot."""
        with self._connect() as connection:
            connection.execute("BEGIN")
            batch = []
            for query_id in dict.fromkeys(query_ids):
                result = self._enterprise_query_rows_on(
                    connection,
                    query_id,
                    actor_user_id,
                )
                if result is None:
                    return None
                batch.append(self._enterprise_receipt(*result))
        return batch

    def _enterprise_receipt(
        self,
        summary: sqlite3.Row,
        rows: list[sqlite3.Row],
    ) -> dict:
        reads = [
            {"service": detail["service"], "status": detail["status"]}
            for _, detail in self._enterprise_read_details(rows)
        ]
        return {**self._enterprise_query_summary(summary), "reads": reads}

    def enterprise_query_history(
        self,
        actor_user_id: str,
        *,
        before: str | None,
        limit: int,
        source: str | None,
        since: str | None,
        until: str | None,
        outcome: str | None,
        service: str | None = None,
        read_errors: bool = False,
    ) -> dict | None:
        """Page owned receipts in a stable order inside the requested filters."""
        filters = [
            "q.actor_user_id = ?",
            "q.resource_type = 'enterprise_query'",
            "q.action = 'enterprise.query'",
            "length(q.resource_id) = 32",
            "q.resource_id NOT GLOB '*[^0-9a-f]*'",
        ]
        params = [actor_user_id]
        if source == "assistant":
            filters.append(f"{_QUERY_SOURCE} IS NULL")
        elif source is not None:
            filters.append(f"{_QUERY_SOURCE} = ?")
            params.append(source)
        for value, clause in (
            (since, "substr(q.created_at, 1, 10) >= ?"),
            (until, "substr(q.created_at, 1, 10) <= ?"),
        ):
            if value is not None:
                filters.append(clause)
                params.append(value)
        if outcome is not None:
            filters.append("json_type(q.detail_json, '$.status') = 'integer'")
            if outcome == "success":
                filters.append(f"{_QUERY_STATUS} BETWEEN 200 AND 299")
            else:
                filters.append(f"{_QUERY_STATUS} BETWEEN 400 AND 599")
        if service is not None or read_errors:
            read_filter = _READ_MATCH
            if service is not None:
                read_filter += (
                    " AND json_extract(r.detail_json, '$.service') = ?"
                )
                params.append(service)
            read_filter += f" AND {_READ_FAILURE}" if read_errors else ""
            filters.append(
                f"EXISTS (SELECT 1 FROM hub_audit_events AS r WHERE {read_filter})",
            )
        scope = " AND ".join(filters)
        with self._connect() as db:
            if before is not None:
                cursor = db.execute(
                    f"SELECT q.created_at, q.event_id FROM hub_audit_events AS q WHERE {scope} AND q.resource_id = ? "
                    "ORDER BY created_at DESC, event_id DESC LIMIT 1",
                    (*params, before),
                ).fetchone()
                if cursor is None:
                    return None
                scope += " AND (created_at, event_id) < (?, ?)"
                params.extend((cursor["created_at"], cursor["event_id"]))
            rows = db.execute(
                f"""
                SELECT q.resource_id, q.created_at, q.detail_json,
                  (SELECT COUNT(*) FROM hub_audit_events AS r WHERE {_READ_MATCH} AND {_READ_FAILURE}) AS failed_reads
                FROM hub_audit_events AS q WHERE {scope}
                ORDER BY q.created_at DESC, q.event_id DESC LIMIT ?
                """,
                (*params, limit + 1),
            ).fetchall()
        items = [
            {
                **self._enterprise_query_summary(row),
                "failed_reads": row["failed_reads"],
            }
            for row in rows[:limit]
        ]
        return {
            "items": items,
            "next_before": items[-1]["query_id"]
            if len(rows) > limit
            else None,
        }

    def enterprise_traffic(self, days: int, observed: datetime) -> dict:
        """Summarize UTC audit activity without exposing actors or identifiers."""
        first = observed.date() - timedelta(days=days - 1)
        daily = {
            (first + timedelta(days=offset)).isoformat(): {
                "total": 0,
                "failed": 0,
            }
            for offset in range(days)
        }
        sources = {
            name: {"total": 0, "failed": 0}
            for name in ("assistant", *CONSOLE_QUERY_SOURCES, "other")
        }
        services = {
            name: {"total": 0, "failed": 0}
            for name in ("knowledge", "jira", "oa", "gitlab")
        }
        with self._connect() as db:
            rows = db.execute(
                f"""
                SELECT substr(q.created_at, 1, 10) AS day, q.action,
                    CASE WHEN q.action = 'enterprise.query' THEN {_QUERY_SOURCE}
                         ELSE json_extract(q.detail_json, '$.service') END AS label,
                    COUNT(*) AS total,
                    SUM(CASE WHEN json_type(q.detail_json, '$.status') = 'integer'
                          AND {_QUERY_STATUS} BETWEEN 400 AND 599 THEN 1 ELSE 0 END) AS failed
                FROM hub_audit_events AS q
                WHERE q.created_at >= ? AND q.created_at <= ? AND q.resource_type = 'enterprise_query'
                  AND q.action IN ('enterprise.query', 'enterprise.read')
                  AND length(q.resource_id) = 32 AND q.resource_id NOT GLOB '*[^0-9a-f]*'
                GROUP BY day, q.action, label
                """,
                (first.isoformat(), observed.isoformat()),
            ).fetchall()
        for row in rows:
            label = row["label"]
            if row["action"] == "enterprise.query":
                source = "assistant" if label is None else label
                groups = (
                    daily[row["day"]],
                    sources.get(source, sources["other"]),
                )
            elif label in services:
                groups = (services[label],)
            else:
                continue
            for group in groups:
                group["total"] += row["total"]
                group["failed"] += row["failed"]
        return {
            "since": first.isoformat(),
            "until": observed.date().isoformat(),
            "observed_at": observed.isoformat(),
            "queries": {
                key: sum(item[key] for item in daily.values())
                for key in ("total", "failed")
            },
            "sources": sources,
            "services": services,
            "days": [{"date": day, **counts} for day, counts in daily.items()],
        }

    def enterprise_query_diagnostics(self, query_id: str) -> dict | None:
        """Return safe timing and phase data for the administrator lookup."""
        result = self._enterprise_query_rows(query_id)
        if result is None:
            return None
        summary, rows = result
        detail = json.loads(summary["detail_json"])
        phase = detail.get("phase")
        return {
            **self._enterprise_query_summary(summary),
            "actor_username": summary["actor_username"],
            "phase": (
                phase
                if isinstance(phase, str) and phase in QUERY_PHASES
                else None
            ),
            "duration_ms": self._enterprise_duration(detail),
            "reads": [
                {
                    "service": read["service"],
                    "status": read["status"],
                    "created_at": row["created_at"],
                    "duration_ms": self._enterprise_duration(read),
                }
                for row, read in self._enterprise_read_details(rows)
            ],
        }

    def _enterprise_query_rows(
        self,
        query_id: str,
        actor_user_id: str | None = None,
    ) -> tuple[sqlite3.Row, list[sqlite3.Row]] | None:
        with self._connect() as connection:
            return self._enterprise_query_rows_on(
                connection,
                query_id,
                actor_user_id,
            )

    @staticmethod
    def _enterprise_query_rows_on(
        connection: sqlite3.Connection,
        query_id: str,
        actor_user_id: str | None,
    ) -> tuple[sqlite3.Row, list[sqlite3.Row]] | None:
        owner_filter = (
            "AND actor_user_id = ?" if actor_user_id is not None else ""
        )
        parameters = (
            (query_id, actor_user_id)
            if actor_user_id is not None
            else (query_id,)
        )
        summary = connection.execute(
            f"""
            SELECT actor_user_id, actor_username, resource_id, created_at, detail_json
            FROM hub_audit_events
            WHERE resource_type = 'enterprise_query' AND resource_id = ?
              AND action = 'enterprise.query' {owner_filter}
            ORDER BY created_at DESC, event_id DESC LIMIT 1
            """,
            parameters,
        ).fetchone()
        if summary is None:
            return None
        rows = connection.execute(
            """
            SELECT created_at, detail_json FROM hub_audit_events
            WHERE actor_user_id = ? AND resource_type = 'enterprise_query'
              AND resource_id = ? AND action = 'enterprise.read'
            ORDER BY created_at, event_id LIMIT 20
            """,
            (summary["actor_user_id"], query_id),
        ).fetchall()
        return summary, rows

    @staticmethod
    def _enterprise_read_details(rows: list[sqlite3.Row]):
        for row in rows:
            detail = json.loads(row["detail_json"])
            service = detail.get("service")
            status = detail.get("status")
            if (
                service in ("knowledge", "jira", "oa", "gitlab")
                and type(status) is int
                and 100 <= status <= 599
            ):
                yield row, detail

    @staticmethod
    def _enterprise_duration(detail: dict) -> int | None:
        elapsed = detail.get("duration_ms")
        return elapsed if type(elapsed) is int and elapsed >= 0 else None

    @staticmethod
    def _enterprise_query_summary(row: sqlite3.Row) -> dict:
        detail = json.loads(row["detail_json"])
        status = detail.get("status")
        return {
            "query_id": row["resource_id"],
            "created_at": row["created_at"],
            "status": (
                status
                if type(status) is int and 100 <= status <= 599
                else None
            ),
            **(
                {"source": detail["source"]}
                if detail.get("source") in CONSOLE_QUERY_SOURCES
                else {}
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
