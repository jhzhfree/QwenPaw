"""Durable, employee-scoped copies of arguments for OA approval requests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from .database import connect_hub_database, utc_now


class OARequestConflict(ValueError):
    """A request key was reused for different arguments."""


class OARequestDataError(RuntimeError):
    """Stored arguments could not be recovered."""


class OARequestStore:
    """Keep request references and encrypted arguments in the Hub database."""

    def __init__(self, database: Path, cipher: Fernet, service_scope: str):
        self.database = database
        self.cipher = cipher
        self.service_scope = service_scope

    def _identity(self, owner: str, key: str) -> tuple[str, str, str]:
        return owner, self.service_scope, key

    def _open(self, identity: tuple[str, str, str], encrypted: bytes) -> dict:
        try:
            stored = json.loads(self.cipher.decrypt(encrypted))
            if stored["identity"] == list(identity) and isinstance(
                stored["arguments"],
                dict,
            ):
                return stored["arguments"]
        except (InvalidToken, ValueError, TypeError, KeyError) as error:
            raise OARequestDataError("OA request data unavailable") from error
        raise OARequestDataError("OA request data unavailable")

    def save(self, owner: str, arguments: dict[str, Any]) -> bool:
        identity = self._identity(owner, arguments["request_key"])
        ciphertext = self.cipher.encrypt(
            json.dumps(
                {"identity": identity, "arguments": arguments}
            ).encode(),
        )
        with connect_hub_database(self.database) as db:
            inserted = db.execute(
                """
                INSERT INTO hub_oa_requests(
                    owner_user_id, service_scope, request_key, order_id,
                    action, expected_version, encrypted_payload, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (owner_user_id, service_scope, request_key)
                DO NOTHING
                """,
                (
                    *identity,
                    arguments["asset_id"],
                    arguments["action"],
                    arguments["expected_version"],
                    ciphertext,
                    utc_now(),
                ),
            )
            if inserted.rowcount:
                return True
            row = db.execute(
                """
                SELECT encrypted_payload FROM hub_oa_requests
                WHERE owner_user_id=? AND service_scope=? AND request_key=?
                """,
                identity,
            ).fetchone()
            if self._open(identity, row["encrypted_payload"]) != arguments:
                raise OARequestConflict("OA request key already in use")
            return False

    def get(self, owner: str, key: str) -> dict | None:
        identity = self._identity(owner, key)
        with connect_hub_database(self.database) as db:
            row = db.execute(
                """
                SELECT encrypted_payload FROM hub_oa_requests
                WHERE owner_user_id=? AND service_scope=? AND request_key=?
                """,
                identity,
            ).fetchone()
        if row is None:
            return None
        return self._open(identity, row["encrypted_payload"])

    def order_ids(self, owner: str, keys: list[str]) -> dict[str, str]:
        """Resolve owned references without opening encrypted arguments."""
        placeholders = ",".join("?" for _ in keys)
        with connect_hub_database(self.database) as db:
            rows = db.execute(
                f"""
                SELECT request_key, order_id FROM hub_oa_requests
                WHERE owner_user_id=? AND service_scope=?
                  AND request_key IN ({placeholders})
                """,
                (owner, self.service_scope, *keys),
            ).fetchall()
        return {row["request_key"]: row["order_id"] for row in rows}

    def list(
        self, owner: str, before: str | None, limit: int, order_id: str | None = None
    ) -> dict:
        order_filter = "AND order_id=?" if order_id is not None else ""
        order_args = (order_id,) if order_id is not None else ()
        with connect_hub_database(self.database) as db:
            rows = db.execute(
                f"""
                SELECT request_key, order_id, action, expected_version, created_at
                FROM hub_oa_requests
                WHERE owner_user_id=? AND service_scope=? {order_filter}
                AND (? IS NULL OR sequence < (
                    SELECT sequence FROM hub_oa_requests
                    WHERE owner_user_id=? AND service_scope=? AND request_key=? {order_filter}
                ))
                ORDER BY sequence DESC LIMIT ?
                """,
                (
                    owner,
                    self.service_scope,
                    *order_args,
                    before,
                    owner,
                    self.service_scope,
                    before,
                    *order_args,
                    limit + 1,
                ),
            ).fetchall()
        items = [dict(row) for row in rows[:limit]]
        return {
            "items": items,
            "next_cursor": items[-1]["request_key"]
            if len(rows) > limit
            else None,
        }
