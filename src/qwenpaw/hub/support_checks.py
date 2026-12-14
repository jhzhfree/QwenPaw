# -*- coding: utf-8 -*-
"""Keep two explicit, employee-owned enterprise access snapshots."""

from __future__ import annotations

import json
from pathlib import Path

from .database import connect_hub_database

_SERVICES = ("knowledge", "jira", "oa", "gitlab")
_STATUSES = (
    "ready",
    "partial",
    "not_configured",
    "not_granted",
    "access_denied",
    "rate_limited",
    "timeout",
    "unavailable",
)


class EmployeeCheckStore:
    def __init__(self, database: Path):
        self.database = database

    @staticmethod
    def _comparison(db, owner: str) -> dict:
        rows = db.execute(
            """
            SELECT checked_at, checks_json FROM hub_enterprise_check_snapshots
            WHERE owner_user_id = ? ORDER BY checked_at DESC, sequence DESC LIMIT 2
            """,
            (owner,),
        ).fetchall()
        snapshots = [
            {
                "checked_at": row["checked_at"],
                "checks": json.loads(row["checks_json"]),
            }
            for row in rows
        ]
        current = snapshots[0] if snapshots else None
        previous = snapshots[1] if len(snapshots) > 1 else None
        changes = []
        if current and previous:
            for service in _SERVICES:
                before = previous["checks"].get(service)
                after = current["checks"].get(service)
                if before != after:
                    changes.append(
                        {"service": service, "before": before, "after": after},
                    )
        return {"current": current, "previous": previous, "changes": changes}

    def recent(self, owner: str) -> dict:
        with connect_hub_database(self.database) as db:
            return self._comparison(db, owner)

    def capture(self, owner: str, report: dict) -> dict:
        checks = {}
        for service in _SERVICES:
            item = report["checks"].get(service)
            if item is None:
                continue
            status = (
                item["status"]
                if item.get("status") in _STATUSES
                else "unavailable"
            )
            projection = {"status": status}
            count_key = {
                "knowledge": "base_count",
                "gitlab": "project_count",
            }.get(service)
            if count_key:
                count = item.get(count_key)
                if type(count) is int and count >= 0:
                    projection["count"] = count
            checks[service] = projection
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "INSERT INTO hub_enterprise_check_snapshots(owner_user_id, checked_at, checks_json) VALUES (?, ?, ?)",
                (owner, report["checked_at"], json.dumps(checks)),
            )
            db.execute(
                """
                DELETE FROM hub_enterprise_check_snapshots WHERE owner_user_id = ? AND sequence NOT IN (
                    SELECT sequence FROM hub_enterprise_check_snapshots
                    WHERE owner_user_id = ? ORDER BY checked_at DESC, sequence DESC LIMIT 2
                )
                """,
                (owner, owner),
            )
            return self._comparison(db, owner)

    def clear(self, owner: str) -> None:
        with connect_hub_database(self.database) as db:
            db.execute(
                "DELETE FROM hub_enterprise_check_snapshots WHERE owner_user_id = ?",
                (owner,),
            )
