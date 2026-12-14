# -*- coding: utf-8 -*-
"""Authentication and account storage for QwenPaw Hub."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import sqlite3
import threading
import time
import uuid
from collections import OrderedDict
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, NoReturn

from .ad_auth import ActiveDirectory, DirectoryIdentity, DirectoryUnavailable
from .user_profile import HubUserProfile
from .credentials import TenantCredentialVault
from .database import (
    connect_hub_database,
    ensure_tenant,
    initialize_hub_database,
    utc_now,
)

_PASSWORD_ITERATIONS = 600_000
_TOKEN_TTL_SECONDS = 7 * 24 * 60 * 60
_AD_TOKEN_TTL_SECONDS = 15 * 60
_AD_SESSION_RECHECK_SECONDS = 30
_AD_SESSION_RETRY_SECONDS = 2
_AD_SESSION_CACHE_SIZE = 4096

HubAuthSource = Literal["local", "ad"]


class HubDatabaseBusyError(RuntimeError):
    """Raised when SQLite cannot acquire the Hub write lock in time."""


@dataclass(frozen=True)
class HubUser:
    """Authenticated QwenPaw Hub identity."""

    user_id: str
    username: str
    role: str
    disabled: bool
    token_version: int
    profile: dict[str, object]
    preferences: dict[str, object]
    metadata: dict[str, object]
    revision: int
    last_login_at: str | None
    created_at: str
    updated_at: str
    auth_source: HubAuthSource = "local"

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    def to_dict(self) -> dict[str, object]:
        return {
            "user_id": self.user_id,
            "username": self.username,
            "role": self.role,
            "auth_source": self.auth_source,
            "disabled": self.disabled,
            "profile": self.profile,
            "preferences": self.preferences,
            "metadata": self.metadata,
            "revision": self.revision,
            "last_login_at": self.last_login_at,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class HubSession:
    """An authenticated account and the expiry of its signed grant."""

    user: HubUser
    expires_at: int
    directory_checked_until: float | None = None

    @property
    def directory_expires_at(self) -> int | None:
        return self.expires_at if self.user.auth_source == "ad" else None


@dataclass(frozen=True)
class _PreparedUser:
    """Initial identity and credential fields for a new Hub record."""

    user_id: str
    username: str
    password_hash: str
    password_salt: str
    created_at: str


@dataclass(frozen=True)
class _DirectoryCheck:
    checked_until: float
    available: bool


class HubAuthService:  # pylint: disable=too-many-public-methods
    """Persist users and issue versioned HMAC bearer tokens."""

    def __init__(
        self,
        database_path: Path,
        credential_vault: TenantCredentialVault,
    ) -> None:
        self.database_path = database_path
        self.credential_vault = credential_vault
        self._registration_lock = threading.Lock()
        self._directory_check_locks = tuple(
            threading.Lock() for _ in range(32)
        )
        self._directory_cache_lock = threading.Lock()
        self._directory_cache: OrderedDict[
            tuple[str, int],
            _DirectoryCheck,
        ] = OrderedDict()
        initialize_hub_database(database_path)
        with self._connect() as connection:
            connection.execute(
                "UPDATE hub_users SET profile_json = json_set("
                "profile_json, '$.workspace_dir', ?) "
                "WHERE json_type(profile_json, '$.workspace_dir') IS NULL",
                (HubUserProfile().workspace_dir,),
            )
        self._token_secret = self.credential_vault.get_or_create_system_secret(
            "TOKEN_SIGNING_SECRET",
        ).encode("ascii")

    def _connect(self) -> sqlite3.Connection:
        return connect_hub_database(self.database_path)

    @property
    def directory_managed(self) -> bool:
        return ActiveDirectory.is_enabled()

    def require_local_accounts(self) -> None:
        """Reject account changes when the directory owns Hub identity."""
        if self.directory_managed:
            raise PermissionError("Manage accounts in Active Directory.")

    def status(self) -> dict[str, object]:
        """Return public bootstrap, registration, and login options."""
        has_users = self.user_count() > 0
        mode = self.registration_mode()
        directory_managed = self.directory_managed
        return {
            "enabled": True,
            "has_users": has_users,
            "bootstrap_required": not directory_managed and not has_users,
            "registration_enabled": mode != "closed",
            "registration_mode": mode,
            "auth_sources": ["ad" if directory_managed else "local"],
            "mode": "hub",
        }

    def user_count(self) -> int:
        with self._connect() as connection:
            return self._user_count(connection)

    def has_enabled_admin(self) -> bool:
        """Return whether public startup has an initialized administrator."""
        with self._connect() as connection:
            row = connection.execute(
                "SELECT 1 FROM hub_users "
                "WHERE role = 'admin' AND disabled = 0 "
                "AND password_hash != '' AND deleted_at IS NULL LIMIT 1",
            ).fetchone()
        return row is not None

    def registration_mode(
        self,
        connection: sqlite3.Connection | None = None,
    ) -> str:
        """Return the single authoritative self-registration policy."""
        if self.directory_managed:
            return "closed"
        if connection is not None:
            return self._registration_mode(connection)
        with self._connect() as current:
            return self._registration_mode(current)

    def registration_enabled(self) -> bool:
        return self.registration_mode() == "open"

    def register(self, username: str, password: str) -> tuple[HubUser, str]:
        """Bootstrap the first admin or register a user when enabled."""
        self.require_local_accounts()
        with self._connect() as connection:
            has_users = self._user_count(connection) > 0
            if has_users and not self._registration_enabled(connection):
                raise PermissionError("Registration is disabled.")
        prepared = self.prepare_user(username, password)
        with self._registration_lock:
            try:
                with self._connect() as connection:
                    connection.execute("BEGIN IMMEDIATE")
                    first_user = self._user_count(connection) == 0
                    if not first_user and not self._registration_enabled(
                        connection,
                    ):
                        raise PermissionError("Registration is disabled.")
                    role = (
                        "admin"
                        if first_user
                        else self._registration_default_role(connection)
                    )
                    user = self._insert_user(connection, prepared, role)
            except sqlite3.IntegrityError as exc:
                raise ValueError(
                    f"Username already exists: {prepared.username}",
                ) from exc
            except sqlite3.OperationalError as exc:
                self._raise_database_busy(exc)
        return user, self.create_token(user)

    def initialize_admin(self, username: str, password: str) -> HubUser:
        """Create the first administrator from a trusted local command."""
        prepared = self.prepare_user(username, password)
        with self._registration_lock:
            try:
                with self._connect() as connection:
                    connection.execute("BEGIN IMMEDIATE")
                    if self._user_count(connection) > 0:
                        raise PermissionError("Hub is already initialized.")
                    return self._insert_user(
                        connection,
                        prepared,
                        "admin",
                    )
            except sqlite3.IntegrityError as exc:
                raise ValueError(
                    f"Username already exists: {prepared.username}",
                ) from exc
            except sqlite3.OperationalError as exc:
                self._raise_database_busy(exc)

    @staticmethod
    def _registration_default_role(
        connection: sqlite3.Connection,
    ) -> str:
        row = connection.execute(
            "SELECT value_json FROM hub_settings WHERE key = ?",
            ("registration_default_role",),
        ).fetchone()
        if row is None:
            return "user"
        return str(json.loads(str(row["value_json"])))

    def create_user(
        self,
        *,
        username: str,
        password: str,
        role: str = "user",
    ) -> HubUser:
        """Create a local Hub account."""
        if role not in {"admin", "user"}:
            raise ValueError(f"Invalid role: {role}")
        prepared = self.prepare_user(username, password)
        try:
            with self._connect() as connection:
                return self._insert_user(connection, prepared, role)
        except sqlite3.IntegrityError as exc:
            raise ValueError(
                f"Username already exists: {prepared.username}",
            ) from exc

    def insert_user(
        self,
        connection: sqlite3.Connection,
        prepared: _PreparedUser,
    ) -> str:
        """Insert a prepared ordinary member in the caller's transaction."""
        return self._insert_user(connection, prepared, "user").user_id

    def prepare_user(self, username: str, password: str) -> _PreparedUser:
        """Validate and hash credentials before a database write lock."""
        self.require_local_accounts()
        normalized_username = username.strip()
        self._validate_credentials(normalized_username, password)
        salt = secrets.token_bytes(16)
        return _PreparedUser(
            user_id=uuid.uuid4().hex,
            username=normalized_username,
            password_hash=self._hash_password(password, salt),
            password_salt=salt.hex(),
            created_at=utc_now(),
        )

    def _insert_user(
        self,
        connection: sqlite3.Connection,
        prepared: _PreparedUser,
        role: str,
    ) -> HubUser:
        """Insert one prepared user through the caller-owned transaction."""
        ensure_tenant(
            connection,
            f"personal-{prepared.user_id}",
            tenant_type="personal",
            display_name=prepared.username,
        )
        connection.execute(
            """
            INSERT INTO hub_users(
                user_id, username, password_hash, password_salt,
                role, disabled, token_version, profile_json,
                preferences_json, metadata_json, revision,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 0, 1, ?, ?, ?, 1, ?, ?)
            """,
            (
                prepared.user_id,
                prepared.username,
                prepared.password_hash,
                prepared.password_salt,
                role,
                HubUserProfile().model_dump_json(),
                '{"schema_version":1}',
                '{"schema_version":1}',
                prepared.created_at,
                prepared.created_at,
            ),
        )
        row = connection.execute(
            "SELECT * FROM hub_users WHERE user_id = ?",
            (prepared.user_id,),
        ).fetchone()
        if row is None:
            raise RuntimeError(
                f"Failed to load created user: {prepared.user_id}",
            )
        return self._user_from_row(row)

    @staticmethod
    def _user_count(connection: sqlite3.Connection) -> int:
        row = connection.execute(
            "SELECT COUNT(*) AS count FROM hub_users "
            "WHERE deleted_at IS NULL",
        ).fetchone()
        return int(row["count"])

    @staticmethod
    def _registration_enabled(connection: sqlite3.Connection) -> bool:
        return HubAuthService._registration_mode(connection) == "open"

    @staticmethod
    def _registration_mode(connection: sqlite3.Connection) -> str:
        row = connection.execute(
            "SELECT value_json FROM hub_settings WHERE key = ?",
            ("registration_mode",),
        ).fetchone()
        return json.loads(row["value_json"]) if row else "closed"

    @staticmethod
    def _raise_database_busy(exc: sqlite3.OperationalError) -> NoReturn:
        error_code = getattr(exc, "sqlite_errorcode", None)
        base_code = error_code & 0xFF if isinstance(error_code, int) else None
        if base_code in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
            raise HubDatabaseBusyError(
                "Hub database is busy; retry shortly.",
            ) from exc
        raise exc

    def authenticate(
        self,
        username: str,
        password: str,
        *,
        auth_source: HubAuthSource | None = None,
    ) -> tuple[HubUser, str]:
        """Verify credentials and return a fresh bearer token."""
        expected_source = "ad" if self.directory_managed else "local"
        if auth_source is not None and auth_source != expected_source:
            raise PermissionError("Invalid username or password.")
        if expected_source == "ad":
            directory = ActiveDirectory()
            identity = directory.authenticate(username.strip(), password)
            if identity is None:
                raise PermissionError("Invalid username or password.")
            if directory.session_checks_enabled():
                try:
                    user = self._verify_directory_login(
                        identity.object_guid,
                        expected_upn=identity.upn,
                    )
                except PermissionError as error:
                    raise PermissionError(
                        "Invalid username or password.",
                    ) from error
            else:
                user = self._record_directory_login(identity)
            return user, self.create_token(user)

        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM hub_users WHERE username = ? COLLATE NOCASE "
                "AND password_hash != '' AND deleted_at IS NULL",
                (username.strip(),),
            ).fetchone()
        if row is None or bool(row["disabled"]):
            raise PermissionError("Invalid username or password.")
        user = self._user_from_row(row)
        salt = bytes.fromhex(str(row["password_salt"]))
        actual_hash = self._hash_password(password, salt)
        if not hmac.compare_digest(actual_hash, str(row["password_hash"])):
            raise PermissionError("Invalid username or password.")
        login_time = utc_now()
        with self._connect() as connection:
            refreshed = connection.execute(
                "UPDATE hub_users SET last_login_at = ?, updated_at = ?, "
                "revision = revision + 1 WHERE user_id = ? AND disabled = 0 "
                "AND deleted_at IS NULL AND token_version = ? RETURNING *",
                (login_time, login_time, user.user_id, user.token_version),
            ).fetchone()
        if refreshed is None:
            raise PermissionError("Invalid username or password.")
        user = self._user_from_row(refreshed)
        return user, self.create_token(user)

    def authenticate_directory_guid(
        self,
        object_guid: uuid.UUID,
    ) -> tuple[HubUser, str]:
        """Create a session after an external provider verified the AD GUID."""
        if (
            not self.directory_managed
            or not ActiveDirectory.session_checks_enabled()
        ):
            raise DirectoryUnavailable(
                "Online directory verification is required.",
            )
        user = self._verify_directory_login(object_guid)
        return user, self.create_token(user)

    def _verify_directory_login(
        self,
        object_guid: uuid.UUID,
        *,
        expected_upn: str | None = None,
    ) -> HubUser:
        with self._directory_lock(object_guid):
            identity = ActiveDirectory().lookup_identity(object_guid)
            if (
                identity is None
                or identity.object_guid != object_guid
                or (
                    expected_upn is not None
                    and identity.upn.casefold() != expected_upn.casefold()
                )
            ):
                raise PermissionError("Directory account is unavailable.")
            user = self._record_directory_login(identity)
            self._remember_directory_check(user, available=True)
            return user

    def revoke_user_sessions(self, user: HubUser) -> None:
        """Invalidate every Hub session issued at the authenticated version."""
        try:
            with self._connect() as connection:
                connection.execute(
                    "UPDATE hub_users SET token_version = token_version + 1, "
                    "revision = revision + 1, updated_at = ? "
                    "WHERE user_id = ? AND token_version = ? "
                    "AND disabled = 0 AND deleted_at IS NULL",
                    (utc_now(), user.user_id, user.token_version),
                )
        except sqlite3.OperationalError as exc:
            self._raise_database_busy(exc)

    def _record_directory_login(self, identity: DirectoryIdentity) -> HubUser:
        """Bind the personal workspace to AD's immutable identity."""
        role = "admin" if identity.is_admin else "user"
        login_time = utc_now()
        guid = str(identity.object_guid)
        try:
            with self._connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute(
                    "SELECT u.* FROM hub_users u JOIN hub_ad_identities a "
                    "ON a.user_id = u.user_id WHERE a.object_guid = ? "
                    "AND u.password_hash = '' AND u.deleted_at IS NULL",
                    (guid,),
                ).fetchone()
                user_id = uuid.uuid4().hex if row is None else row["user_id"]
                # A verified UPN can move to another GUID. Revoke the former
                # owner's sessions and retain that identity's workspace.
                connection.execute(
                    "UPDATE hub_users SET disabled = 1, "
                    "token_version = token_version + 1, revision = revision + 1, "
                    "updated_at = ? WHERE username = ? AND user_id != ? "
                    "AND password_hash = '' AND disabled = 0 "
                    "AND deleted_at IS NULL",
                    (login_time, identity.upn, user_id),
                )
                if row is None:
                    prepared = _PreparedUser(
                        user_id,
                        identity.upn,
                        "",
                        "",
                        login_time,
                    )
                    self._insert_user(connection, prepared, role)
                    connection.execute(
                        "INSERT INTO hub_ad_identities(user_id, object_guid) "
                        "VALUES (?, ?)",
                        (user_id, guid),
                    )
                    authorization_changed = False
                else:
                    authorization_changed = row["role"] != role or bool(
                        row["disabled"],
                    )
                refreshed = connection.execute(
                    "UPDATE hub_users SET username = ?, role = ?, "
                    "disabled = 0, token_version = token_version + ?, "
                    "last_login_at = ?, "
                    "updated_at = ?, revision = revision + 1 "
                    "WHERE user_id = ? RETURNING *",
                    (
                        identity.upn,
                        role,
                        int(authorization_changed),
                        login_time,
                        login_time,
                        user_id,
                    ),
                ).fetchone()
                return self._user_from_row(refreshed)
        except sqlite3.IntegrityError as exc:
            raise PermissionError(
                "Directory identity conflicts with a Hub record.",
            ) from exc
        except sqlite3.OperationalError as exc:
            self._raise_database_busy(exc)

    def create_token(self, user: HubUser) -> str:
        """Issue a signed token tied to the user's current token version."""
        now = int(time.time())
        payload = {
            "sub": user.user_id,
            "ver": user.token_version,
            "iat": now,
            "exp": now
            + (
                _AD_TOKEN_TTL_SECONDS
                if user.auth_source == "ad"
                else _TOKEN_TTL_SECONDS
            ),
            "auth_source": user.auth_source,
        }
        return self.sign_token_payload(payload)

    def sign_token_payload(self, payload: dict[str, object]) -> str:
        """Sign a payload; callers must validate its purpose on receipt."""
        encoded = base64.urlsafe_b64encode(
            json.dumps(payload, separators=(",", ":")).encode("utf-8"),
        ).decode("ascii")
        signature = hmac.new(
            self._signing_secret(),
            encoded.encode("ascii"),
            hashlib.sha256,
        ).hexdigest()
        return f"{encoded}.{signature}"

    def read_token_payload(self, token: str) -> dict[str, object] | None:
        """Verify signature and expiry before interpreting token claims."""
        try:
            encoded, signature = token.split(".", 1)
            expected = hmac.new(
                self._signing_secret(),
                encoded.encode("ascii"),
                hashlib.sha256,
            ).hexdigest()
            if not hmac.compare_digest(signature, expected):
                return None
            payload = json.loads(base64.urlsafe_b64decode(encoded))
            if not isinstance(payload, dict):
                return None
            if int(payload["exp"]) <= int(time.time()):
                return None
            return payload
        except (KeyError, TypeError, ValueError):
            return None

    def _directory_lock(self, guid: uuid.UUID) -> AbstractContextManager[bool]:
        locks = self._directory_check_locks
        return locks[guid.int % len(locks)]

    def _cached_directory_check(self, user: HubUser) -> float | None:
        key = (user.user_id, user.token_version)
        with self._directory_cache_lock:
            cached = self._directory_cache.get(key)
            if cached is None or cached.checked_until <= time.monotonic():
                return None
            if not cached.available:
                raise DirectoryUnavailable("Active Directory is unavailable.")
            self._directory_cache.move_to_end(key)
            return cached.checked_until

    def _remember_directory_check(
        self,
        user: HubUser,
        *,
        available: bool,
    ) -> float:
        interval = (
            _AD_SESSION_RECHECK_SECONDS
            if available
            else _AD_SESSION_RETRY_SECONDS
        )
        checked_until = time.monotonic() + interval
        key = (user.user_id, user.token_version)
        with self._directory_cache_lock:
            self._directory_cache[key] = _DirectoryCheck(
                checked_until,
                available,
            )
            self._directory_cache.move_to_end(key)
            if len(self._directory_cache) > _AD_SESSION_CACHE_SIZE:
                self._directory_cache.popitem(last=False)
        return checked_until

    def _check_directory_session(self, user: HubUser) -> float | None:
        checked_until = self._cached_directory_check(user)
        if checked_until is not None:
            return checked_until
        with self._connect() as connection:
            row = connection.execute(
                "SELECT object_guid FROM hub_ad_identities WHERE user_id = ?",
                (user.user_id,),
            ).fetchone()
        if row is None:
            return None
        guid = uuid.UUID(row["object_guid"])
        with self._directory_lock(guid):
            # Another request or a fresh login may have checked while we waited.
            checked_until = self._cached_directory_check(user)
            if checked_until is not None:
                return checked_until
            current = self.get_user(user.user_id)
            if (
                current is None
                or current.disabled
                or current.token_version != user.token_version
            ):
                return None
            try:
                identity = ActiveDirectory().lookup_identity(guid)
            except DirectoryUnavailable:
                self._remember_directory_check(user, available=False)
                raise
            if identity is None or identity.is_admin != user.is_admin:
                self._revoke_directory_session(user, identity)
                return None
            current = self.get_user(user.user_id)
            if (
                current is None
                or current.disabled
                or current.token_version != user.token_version
            ):
                return None
            return self._remember_directory_check(user, available=True)

    def _revoke_directory_session(
        self,
        user: HubUser,
        identity: DirectoryIdentity | None,
    ) -> None:
        """Persist a confirmed directory change against the observed version."""
        role = (
            user.role
            if identity is None
            else "admin"
            if identity.is_admin
            else "user"
        )
        try:
            with self._connect() as connection:
                connection.execute(
                    "UPDATE hub_users SET disabled = ?, role = ?, "
                    "token_version = token_version + 1, revision = revision + 1, "
                    "updated_at = ? WHERE user_id = ? AND token_version = ? "
                    "AND password_hash = '' AND deleted_at IS NULL",
                    (
                        int(identity is None),
                        role,
                        utc_now(),
                        user.user_id,
                        user.token_version,
                    ),
                )
        except sqlite3.OperationalError as exc:
            self._raise_database_busy(exc)

    def _load_session(
        self,
        user_id: str,
        version: int,
        source: object,
        expires_at: int,
    ) -> HubSession | None:
        if expires_at <= time.time():
            return None
        expected_source = "ad" if self.directory_managed else "local"
        if source != expected_source:
            return None
        user = self.get_user(user_id)
        if (
            user is None
            or user.disabled
            or user.token_version != version
            or user.auth_source != expected_source
        ):
            return None
        checked_until = None
        if (
            user.auth_source == "ad"
            and ActiveDirectory.session_checks_enabled()
        ):
            checked_until = self._check_directory_session(user)
            if checked_until is None:
                return None
        if expires_at <= time.time():
            return None
        return HubSession(user, expires_at, checked_until)

    def session_from_payload(
        self,
        payload: dict[str, object],
    ) -> HubSession | None:
        """Validate the subject of an already verified signed payload."""
        try:
            user_id = str(payload["sub"])
            version = int(str(payload["ver"]))
            expires_at = int(str(payload["exp"]))
        except (KeyError, TypeError, ValueError):
            return None
        return self._load_session(
            user_id,
            version,
            payload.get("auth_source", "local"),
            expires_at,
        )

    def refresh_session(self, session: HubSession) -> HubSession | None:
        """Recheck access for an already authenticated runtime connection."""
        user = session.user
        return self._load_session(
            user.user_id,
            user.token_version,
            user.auth_source,
            session.expires_at,
        )

    def current_workload_user(self, user_id: str) -> HubUser | None:
        """Resolve a registered employee workload with the current directory policy."""
        user = self.get_user(user_id)
        if user is None:
            return None
        session = self._load_session(
            user.user_id,
            user.token_version,
            user.auth_source,
            int(time.time()) + 60,
        )
        return session.user if session is not None else None

    def verify_session(self, token: str) -> HubSession | None:
        """Accept account tokens only, never scoped resource sessions."""
        payload = self.read_token_payload(token)
        if payload is None or "purpose" in payload:
            return None
        return self.session_from_payload(payload)

    def verify_token(self, token: str) -> HubUser | None:
        session = self.verify_session(token)
        return session.user if session is not None else None

    def list_users(self) -> list[HubUser]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM hub_users WHERE deleted_at IS NULL "
                "ORDER BY created_at, username",
            ).fetchall()
        return [self._user_from_row(row) for row in rows]

    def list_users_page(
        self,
        *,
        page: int,
        page_size: int,
        query: str | None = None,
        role: str | None = None,
        disabled: bool | None = None,
    ) -> tuple[list[HubUser], int]:
        """Return one filtered account page and the matching total."""
        clauses: list[str] = ["deleted_at IS NULL"]
        if self.directory_managed:
            clauses.append("password_hash = ''")
            if disabled is None:
                disabled = False
        parameters: list[object] = []
        if query:
            clauses.append("(username LIKE ? OR user_id LIKE ?)")
            pattern = f"%{query}%"
            parameters.extend([pattern, pattern])
        if role:
            if role not in {"admin", "user"}:
                raise ValueError(f"Invalid role: {role}")
            clauses.append("role = ?")
            parameters.append(role)
        if disabled is not None:
            clauses.append("disabled = ?")
            parameters.append(int(disabled))
        where = f" WHERE {' AND '.join(clauses)}"
        with self._connect() as connection:
            total_row = connection.execute(
                f"SELECT COUNT(*) AS count FROM hub_users{where}",
                parameters,
            ).fetchone()
            rows = connection.execute(
                f"SELECT * FROM hub_users{where} "
                "ORDER BY created_at DESC, username "
                "LIMIT ? OFFSET ?",
                (*parameters, page_size, (page - 1) * page_size),
            ).fetchall()
        return (
            [self._user_from_row(row) for row in rows],
            int(total_row["count"]),
        )

    def get_user(self, user_id: str) -> HubUser | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM hub_users WHERE user_id = ? "
                "AND deleted_at IS NULL",
                (user_id,),
            ).fetchone()
        return self._user_from_row(row) if row is not None else None

    def get_users(self, user_ids: set[str]) -> dict[str, HubUser]:
        """Return active users for a batch of user identifiers."""
        if not user_ids:
            return {}
        ordered_ids = sorted(user_ids)
        placeholders = ", ".join("?" for _ in ordered_ids)
        with self._connect() as connection:
            rows = connection.execute(
                f"SELECT * FROM hub_users "
                f"WHERE user_id IN ({placeholders}) "
                f"AND deleted_at IS NULL",
                ordered_ids,
            ).fetchall()
        return {str(row["user_id"]): self._user_from_row(row) for row in rows}

    def update_user(
        self,
        user_id: str,
        *,
        role: str | None = None,
        disabled: bool | None = None,
        actor_user_id: str | None = None,
        profile: dict[str, object] | None = None,
    ) -> HubUser:
        """Update authorization state and invalidate all existing tokens."""
        self.require_local_accounts()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM hub_users WHERE user_id = ? "
                "AND deleted_at IS NULL",
                (user_id,),
            ).fetchone()
            if row is None:
                raise KeyError(user_id)
            current = self._user_from_row(row)
            next_profile = HubUserProfile.model_validate(
                {**current.profile, **(profile or {})},
            ).model_dump_json()
            next_role = role if role is not None else current.role
            next_disabled = (
                disabled if disabled is not None else current.disabled
            )
            if next_role not in {"admin", "user"}:
                raise ValueError(f"Invalid role: {next_role}")
            authorization_changed = (
                next_role != current.role or next_disabled != current.disabled
            )
            if actor_user_id == user_id and authorization_changed:
                raise ValueError(
                    "Administrators cannot change their own role or "
                    "account status.",
                )
            if current.is_admin and (next_role != "admin" or next_disabled):
                count_row = connection.execute(
                    "SELECT COUNT(*) AS count FROM hub_users "
                    "WHERE role = 'admin' AND disabled = 0 "
                    "AND deleted_at IS NULL",
                ).fetchone()
                if int(count_row["count"]) <= 1:
                    raise ValueError(
                        "The last active administrator cannot be disabled "
                        "or demoted.",
                    )
            connection.execute(
                """
                UPDATE hub_users SET role = ?, disabled = ?, profile_json = ?,
                    token_version = token_version + 1,
                    revision = revision + 1, updated_at = ?
                WHERE user_id = ?
                """,
                (
                    next_role,
                    int(next_disabled),
                    next_profile,
                    utc_now(),
                    user_id,
                ),
            )
            updated_row = connection.execute(
                "SELECT * FROM hub_users WHERE user_id = ? "
                "AND deleted_at IS NULL",
                (user_id,),
            ).fetchone()
            if updated_row is None:
                raise KeyError(user_id)
            return self._user_from_row(updated_row)

    def change_password(self, user_id: str, password: str) -> HubUser:
        """Replace a user's password and invalidate existing sessions."""
        self.require_local_accounts()
        current = self.get_user(user_id)
        if current is None:
            raise KeyError(user_id)
        if current.auth_source == "ad":
            raise ValueError("Change your password in Active Directory.")
        self._validate_credentials(current.username, password)
        salt = secrets.token_bytes(16)
        password_hash = self._hash_password(password, salt)
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE hub_users SET password_hash = ?, password_salt = ?,
                    token_version = token_version + 1,
                    revision = revision + 1, updated_at = ?
                WHERE user_id = ? AND deleted_at IS NULL
                """,
                (
                    password_hash,
                    salt.hex(),
                    utc_now(),
                    user_id,
                ),
            )
        updated = self.get_user(user_id)
        if updated is None:
            raise KeyError(user_id)
        return updated

    def _signing_secret(self) -> bytes:
        return self._token_secret

    @staticmethod
    def _hash_password(password: str, salt: bytes) -> str:
        return hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            salt,
            _PASSWORD_ITERATIONS,
        ).hex()

    @staticmethod
    def _validate_credentials(username: str, password: str) -> None:
        if not username or len(username) > 64:
            raise ValueError("Username must contain 1-64 characters.")
        if len(password) < 8:
            raise ValueError("Password must contain at least 8 characters.")

    @staticmethod
    def _user_from_row(row: sqlite3.Row) -> HubUser:
        return HubUser(
            user_id=str(row["user_id"]),
            username=str(row["username"]),
            role=str(row["role"]),
            auth_source="local" if row["password_hash"] else "ad",
            disabled=bool(row["disabled"]),
            token_version=int(row["token_version"]),
            profile=HubUserProfile.model_validate_json(
                str(row["profile_json"]),
            ).model_dump(),
            preferences=json.loads(str(row["preferences_json"])),
            metadata=json.loads(str(row["metadata_json"])),
            revision=int(row["revision"]),
            last_login_at=(
                str(row["last_login_at"])
                if row["last_login_at"] is not None
                else None
            ),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )
