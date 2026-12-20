# -*- coding: utf-8 -*-
"""Durable, employee-scoped copies of arguments for OA approval requests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from .database import connect_hub_database, utc_now

OA_REQUEST_CIPHER = "OA_REQUEST_CIPHER"

_SUMMARY = """
    SELECT request_key, order_id, action, expected_version, created_at, retry_of,
      (SELECT successor.request_key FROM hub_oa_requests AS successor
       WHERE successor.owner_user_id=application.owner_user_id
         AND successor.service_scope=application.service_scope
         AND successor.retry_of=application.request_key) AS successor_key
    FROM hub_oa_requests AS application
"""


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

    def _sealed(
        self, db, owner: str, key: str, asset: str | None, version: int | None
    ) -> bool:
        return (
            db.execute(
                "SELECT 1 FROM hub_oa_requests o JOIN hub_gateway_archive a "
                "ON a.service = 'oa' AND a.service_scope = o.service_scope "
                "AND a.owner_user_id = o.owner_user_id AND a.request_key = o.request_key "
                "WHERE o.owner_user_id = ? AND o.service_scope = ? AND a.sealed_at IS NOT NULL "
                "AND (o.request_key = ? OR (o.order_id = ? AND o.expected_version = ?)) LIMIT 1",
                (*self._identity(owner, key), asset, version),
            ).fetchone()
            is not None
        )

    def sealed(
        self,
        owner: str,
        key: str,
        asset: str | None = None,
        version: int | None = None,
    ) -> bool:
        with connect_hub_database(self.database) as db:
            return self._sealed(db, owner, key, asset, version)

    def save(
        self,
        owner: str,
        arguments: dict[str, Any],
        retry_of: str | None = None,
        *,
        archive: OARequestStore | None = None,
        cleared_archive: frozenset[int] = frozenset(),
    ) -> bool:
        identity = self._identity(owner, arguments["request_key"])
        ciphertext = self.cipher.encrypt(
            json.dumps(
                {"identity": identity, "arguments": arguments},
            ).encode(),
        )
        with connect_hub_database(self.database) as db:
            db.execute("BEGIN IMMEDIATE")
            if self._sealed(
                db,
                owner,
                arguments["request_key"],
                arguments["asset_id"],
                arguments["expected_version"],
            ):
                raise OARequestConflict(
                    "The original OA application is sealed in the archive"
                )
            if archive is not None:
                for row in archive._conflicts(db, owner, arguments):
                    if (
                        row["request_key"] == arguments["request_key"]
                        or row["sequence"] not in cleared_archive
                    ):
                        raise OARequestConflict(
                            "Check the original OA application before submitting on this connection",
                        )
            inserted = db.execute(
                """
                INSERT INTO hub_oa_requests(
                    owner_user_id, service_scope, request_key, order_id,
                    action, expected_version, encrypted_payload, created_at,
                    retry_of
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT DO NOTHING
                """,
                (
                    *identity,
                    arguments["asset_id"],
                    arguments["action"],
                    arguments["expected_version"],
                    ciphertext,
                    utc_now(),
                    retry_of,
                ),
            )
            if inserted.rowcount:
                return True
            row = db.execute(
                """
                SELECT encrypted_payload, retry_of FROM hub_oa_requests
                WHERE owner_user_id=? AND service_scope=? AND request_key=?
                """,
                identity,
            ).fetchone()
            if row is None:
                raise OARequestConflict(
                    "OA request already has a linked reapplication",
                )
            if (
                row["retry_of"] != retry_of
                or self._open(
                    identity,
                    row["encrypted_payload"],
                )
                != arguments
            ):
                raise OARequestConflict("OA request key already in use")
            return False

    def _conflicts(self, db, owner: str, arguments: dict) -> list[dict]:
        rows = db.execute(
            "SELECT sequence, request_key FROM hub_oa_requests "
            "WHERE owner_user_id = ? AND service_scope = ? "
            "AND (request_key = ? OR (order_id = ? AND expected_version = ?))",
            (
                *self._identity(owner, arguments["request_key"]),
                arguments["asset_id"],
                arguments["expected_version"],
            ),
        ).fetchall()
        return [dict(row) for row in rows]

    def conflicts(self, owner: str, arguments: dict) -> list[dict]:
        with connect_hub_database(self.database) as db:
            return self._conflicts(db, owner, arguments)

    def successor(self, owner: str, key: str) -> str | None:
        with connect_hub_database(self.database) as db:
            row = db.execute(
                "SELECT request_key FROM hub_oa_requests "
                "WHERE owner_user_id=? AND service_scope=? AND retry_of=?",
                self._identity(owner, key),
            ).fetchone()
        return row["request_key"] if row is not None else None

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

    def summary(self, owner: str, key: str) -> dict | None:
        with connect_hub_database(self.database) as db:
            row = db.execute(
                _SUMMARY
                + "WHERE owner_user_id=? AND service_scope=? AND request_key=?",
                self._identity(owner, key),
            ).fetchone()
        return self._summary_fields(row) if row is not None else None

    @staticmethod
    def _summary_fields(row) -> dict:
        return {
            key: value for key, value in dict(row).items() if value is not None
        }

    def list(
        self,
        owner: str,
        before: str | None,
        limit: int,
        order_id: str | None = None,
    ) -> dict:
        order_filter = "AND order_id=?" if order_id is not None else ""
        order_args = (order_id,) if order_id is not None else ()
        with connect_hub_database(self.database) as db:
            rows = db.execute(
                _SUMMARY
                + f"""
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
        items = [self._summary_fields(row) for row in rows[:limit]]
        return {
            "items": items,
            "next_cursor": items[-1]["request_key"]
            if len(rows) > limit
            else None,
        }
