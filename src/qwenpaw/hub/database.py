# -*- coding: utf-8 -*-
"""Stable SQLite schema and extension storage for QwenPaw Hub."""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from types import TracebackType
from typing import Any, Literal

from .config_migration import migrate_hub_settings

_SCHEMA_GENERATION = "hub-v1"
_JSON_DEFAULT = '{"schema_version":1}'


class _HubConnection(sqlite3.Connection):
    """Close the database handle after committing or rolling back."""

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> Literal[False]:
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


def utc_now() -> str:
    """Return one sortable UTC timestamp."""
    return datetime.now(timezone.utc).isoformat()


def connect_hub_database(database_path: Path) -> sqlite3.Connection:
    """Open a consistently configured Hub database connection."""
    connection = sqlite3.connect(
        database_path,
        timeout=5,
        factory=_HubConnection,
    )
    configured = False
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        configured = True
        return connection
    finally:
        if not configured:
            connection.close()


def initialize_hub_database(database_path: Path) -> None:
    """Create and validate the unpublished Hub schema generation."""
    database_path.parent.mkdir(parents=True, exist_ok=True)
    with connect_hub_database(database_path) as connection:
        connection.execute("PRAGMA journal_mode = WAL")
        existing = _existing_hub_tables(connection)
        if existing and not _is_current_generation(connection):
            raise RuntimeError(
                "Unsupported pre-release Hub database schema. Back up and "
                "recreate control.db for this PR build.",
            )
        _validate_existing_columns(connection)
        connection.executescript(_SCHEMA_SQL)
        migrate_usernames = _has_global_username_constraint(connection)
        if migrate_usernames:
            # Replacing the parent table requires keeping its referring rows.
            connection.execute("PRAGMA foreign_keys = OFF")
        connection.execute("BEGIN IMMEDIATE")
        if migrate_usernames and _has_global_username_constraint(connection):
            _migrate_usernames(connection)
        for index in _HUB_USER_INDEXES:
            connection.execute(index)
        if "retry_of" not in _table_columns(connection, "hub_oa_requests"):
            connection.execute(
                "ALTER TABLE hub_oa_requests ADD COLUMN retry_of TEXT",
            )
        runs = _table_columns(connection, "hub_delivery_test_runs")
        for column, definition in (
            ("eac_endpoint", "TEXT"),
            ("legacy_endpoint", "TEXT"),
            ("submit_started", "INTEGER"),
            ("observe_only", "INTEGER NOT NULL DEFAULT 0"),
            ("handoff_approval_id", "TEXT"),
        ):
            if column not in runs:
                connection.execute(
                    f"ALTER TABLE hub_delivery_test_runs ADD COLUMN {column} {definition}",
                )
        connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_oa_requests_retry "
            "ON hub_oa_requests(owner_user_id, service_scope, retry_of) "
            "WHERE retry_of IS NOT NULL",
        )
        migrated = migrate_hub_settings(connection, utc_now())
        connection.execute(
            "INSERT OR IGNORE INTO hub_schema(key, value) VALUES (?, ?)",
            ("schema_generation", _SCHEMA_GENERATION),
        )
        connection.execute(
            "INSERT OR IGNORE INTO hub_settings("
            "key, value_json, schema_version, revision, updated_at) "
            "VALUES (?, ?, 1, 1, ?)",
            ("registration_mode", '"closed"', utc_now()),
        )
        connection.execute(
            "INSERT OR IGNORE INTO hub_settings("
            "key, value_json, schema_version, revision, updated_at) "
            "VALUES (?, ?, 1, 1, ?)",
            ("registration_default_role", '"user"', utc_now()),
        )
        _validate_schema(connection)
    if migrated:
        logging.getLogger(__name__).info(
            "Upgraded legacy Hub registration and model settings",
        )


def ensure_tenant(
    connection: sqlite3.Connection,
    tenant_id: str,
    *,
    tenant_type: str = "external",
    display_name: str | None = None,
) -> None:
    """Register a tenant identity without changing an existing tenant."""
    now = utc_now()
    connection.execute(
        "INSERT OR IGNORE INTO hub_tenants("
        "tenant_id, tenant_type, display_name, status, profile_json, "
        "config_json, metadata_json, revision, created_at, updated_at) "
        "VALUES (?, ?, ?, 'active', ?, ?, ?, 1, ?, ?)",
        (
            tenant_id,
            tenant_type,
            display_name,
            _JSON_DEFAULT,
            _JSON_DEFAULT,
            _JSON_DEFAULT,
            now,
            now,
        ),
    )


def _existing_hub_tables(connection: sqlite3.Connection) -> set[str]:
    rows = connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND "
        "(name LIKE 'hub_%' OR name IN "
        "('runtimes', 'tenant_credentials', 'schema_meta'))",
    ).fetchall()
    return {str(row["name"]) for row in rows}


def _is_current_generation(connection: sqlite3.Connection) -> bool:
    tables = _existing_hub_tables(connection)
    if "hub_schema" not in tables:
        return False
    row = connection.execute(
        "SELECT value FROM hub_schema WHERE key = 'schema_generation'",
    ).fetchone()
    return row is not None and str(row["value"]) == _SCHEMA_GENERATION


def _validate_existing_columns(connection: sqlite3.Connection) -> None:
    tables = _existing_hub_tables(connection)
    for table, required in _REQUIRED_COLUMNS.items():
        if table not in tables:
            continue
        actual = _table_columns(connection, table)
        missing = required - actual
        if missing:
            raise RuntimeError(
                f"Invalid Hub table {table}; missing columns: "
                f"{', '.join(sorted(missing))}",
            )


def _validate_schema(connection: sqlite3.Connection) -> None:
    tables = _existing_hub_tables(connection)
    missing_tables = set(_REQUIRED_COLUMNS) - tables
    if missing_tables:
        raise RuntimeError(
            f"Invalid Hub schema; missing tables: "
            f"{', '.join(sorted(missing_tables))}",
        )
    _validate_existing_columns(connection)


def _table_columns(
    connection: sqlite3.Connection,
    table: str,
) -> set[str]:
    rows = connection.execute(f"PRAGMA table_info({table})").fetchall()
    return {str(row["name"]) for row in rows}


def _has_global_username_constraint(connection: sqlite3.Connection) -> bool:
    return (
        connection.execute(
            "SELECT 1 FROM pragma_index_list('hub_users') AS idx "
            "JOIN pragma_index_info(idx.name) AS col "
            "WHERE idx.origin = 'u' AND col.name = 'username'",
        ).fetchone()
        is not None
    )


def _migrate_usernames(connection: sqlite3.Connection) -> None:
    """Preserve user IDs and foreign keys while changing name uniqueness."""
    connection.execute(f"CREATE TABLE hub_users_new {_HUB_USER_COLUMNS}")
    new_columns = _table_columns(connection, "hub_users_new")
    if new_columns != _table_columns(connection, "hub_users"):
        raise RuntimeError("Hub user migration found unexpected columns.")
    columns = ", ".join(sorted(new_columns))
    connection.execute(
        f"INSERT INTO hub_users_new ({columns}) SELECT {columns} FROM hub_users",
    )
    connection.execute("DROP TABLE hub_users")
    connection.execute("ALTER TABLE hub_users_new RENAME TO hub_users")
    if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise RuntimeError("Hub user migration would break a foreign key.")


class HubExtensionStore:
    """Store namespaced, non-secret extensions outside core tables."""

    def __init__(self, database_path: Path) -> None:
        self.database_path = database_path
        initialize_hub_database(database_path)

    def put(
        self,
        *,
        resource_type: str,
        resource_id: str,
        namespace: str,
        key: str,
        value: dict[str, Any],
        schema_version: int = 1,
    ) -> int:
        """Create or replace one versioned extension document."""
        if not all((resource_type, resource_id, namespace, key)):
            raise ValueError("Extension identity fields are required.")
        if schema_version < 1:
            raise ValueError("schema_version must be positive.")
        now = utc_now()
        value_json = json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
        )
        with connect_hub_database(self.database_path) as connection:
            connection.execute(
                "INSERT INTO hub_resource_extensions("
                "resource_type, resource_id, namespace, extension_key, "
                "value_json, schema_version, revision, created_at, "
                "updated_at) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?) "
                "ON CONFLICT(resource_type, resource_id, namespace, "
                "extension_key) DO UPDATE SET "
                "value_json = excluded.value_json, "
                "schema_version = excluded.schema_version, "
                "revision = hub_resource_extensions.revision + 1, "
                "updated_at = excluded.updated_at",
                (
                    resource_type,
                    resource_id,
                    namespace,
                    key,
                    value_json,
                    schema_version,
                    now,
                    now,
                ),
            )
            row = connection.execute(
                "SELECT revision FROM hub_resource_extensions WHERE "
                "resource_type = ? AND resource_id = ? AND namespace = ? "
                "AND extension_key = ?",
                (resource_type, resource_id, namespace, key),
            ).fetchone()
        return int(row["revision"])

    def get(
        self,
        *,
        resource_type: str,
        resource_id: str,
        namespace: str,
        key: str,
    ) -> dict[str, Any] | None:
        """Return one extension document and its format metadata."""
        with connect_hub_database(self.database_path) as connection:
            row = connection.execute(
                "SELECT value_json, schema_version, revision, updated_at "
                "FROM hub_resource_extensions WHERE resource_type = ? "
                "AND resource_id = ? AND namespace = ? "
                "AND extension_key = ?",
                (resource_type, resource_id, namespace, key),
            ).fetchone()
        if row is None:
            return None
        return {
            "value": json.loads(str(row["value_json"])),
            "schema_version": int(row["schema_version"]),
            "revision": int(row["revision"]),
            "updated_at": str(row["updated_at"]),
        }


_HUB_USER_COLUMNS = """(
    user_id TEXT PRIMARY KEY,
    username TEXT NOT NULL COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    password_salt TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('admin', 'user')),
    disabled INTEGER NOT NULL DEFAULT 0,
    token_version INTEGER NOT NULL DEFAULT 1,
    profile_json TEXT NOT NULL CHECK(json_valid(profile_json)),
    preferences_json TEXT NOT NULL CHECK(json_valid(preferences_json)),
    metadata_json TEXT NOT NULL CHECK(json_valid(metadata_json)),
    revision INTEGER NOT NULL DEFAULT 1,
    last_login_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT
)"""

_HUB_USER_INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_users_role_disabled "
    "ON hub_users(role, disabled)",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_local_usernames "
    "ON hub_users(username) WHERE password_hash != ''",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_active_directory_usernames "
    "ON hub_users(username) WHERE password_hash = '' "
    "AND disabled = 0 AND deleted_at IS NULL",
)

_SCHEMA_SQL = f"""
CREATE TABLE IF NOT EXISTS hub_schema (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS hub_tenants (
    tenant_id TEXT PRIMARY KEY,
    tenant_type TEXT NOT NULL,
    display_name TEXT,
    status TEXT NOT NULL,
    profile_json TEXT NOT NULL CHECK(json_valid(profile_json)),
    config_json TEXT NOT NULL CHECK(json_valid(config_json)),
    metadata_json TEXT NOT NULL CHECK(json_valid(metadata_json)),
    revision INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT
);

CREATE TABLE IF NOT EXISTS hub_users {_HUB_USER_COLUMNS};

CREATE TABLE IF NOT EXISTS hub_ad_identities (
    user_id TEXT PRIMARY KEY REFERENCES hub_users(user_id),
    object_guid TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS runtimes (
    runtime_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    owner_user_id TEXT NOT NULL,
    runtime_type TEXT NOT NULL,
    provisioner TEXT NOT NULL,
    desired_state TEXT NOT NULL,
    observed_state TEXT NOT NULL,
    endpoint_json TEXT NOT NULL CHECK(json_valid(endpoint_json)),
    storage_json TEXT NOT NULL CHECK(json_valid(storage_json)),
    config_json TEXT NOT NULL CHECK(json_valid(config_json)),
    status_json TEXT NOT NULL CHECK(json_valid(status_json)),
    metadata_json TEXT NOT NULL CHECK(json_valid(metadata_json)),
    revision INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    deleted_at TEXT
);

CREATE TABLE IF NOT EXISTS tenant_credentials (
    credential_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    scope TEXT NOT NULL,
    credential_name TEXT NOT NULL,
    encrypted_value TEXT NOT NULL,
    encryption_scheme TEXT NOT NULL,
    encryption_key_id TEXT NOT NULL,
    secret_type TEXT NOT NULL,
    metadata_json TEXT NOT NULL CHECK(json_valid(metadata_json)),
    revision INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (tenant_id, scope, credential_name)
);

CREATE TABLE IF NOT EXISTS hub_settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL CHECK(json_valid(value_json)),
    schema_version INTEGER NOT NULL DEFAULT 1,
    metadata_json TEXT NOT NULL DEFAULT '{_JSON_DEFAULT}'
        CHECK(json_valid(metadata_json)),
    revision INTEGER NOT NULL DEFAULT 1,
    updated_by_user_id TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS hub_audit_events (
    event_id TEXT PRIMARY KEY,
    actor_user_id TEXT NOT NULL,
    actor_username TEXT NOT NULL,
    action TEXT NOT NULL,
    resource_type TEXT NOT NULL,
    resource_id TEXT NOT NULL,
    outcome TEXT NOT NULL,
    request_id TEXT,
    correlation_id TEXT,
    remote_address TEXT,
    detail_json TEXT NOT NULL CHECK(json_valid(detail_json)),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS hub_resource_extensions (
    resource_type TEXT NOT NULL,
    resource_id TEXT NOT NULL,
    namespace TEXT NOT NULL,
    extension_key TEXT NOT NULL,
    value_json TEXT NOT NULL CHECK(json_valid(value_json)),
    schema_version INTEGER NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (
        resource_type,
        resource_id,
        namespace,
        extension_key
    )
);

CREATE TABLE IF NOT EXISTS hub_oa_requests (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_user_id TEXT NOT NULL REFERENCES hub_users(user_id),
    service_scope TEXT NOT NULL,
    request_key TEXT NOT NULL,
    order_id TEXT NOT NULL,
    action TEXT NOT NULL,
    expected_version INTEGER NOT NULL,
    encrypted_payload BLOB NOT NULL,
    created_at TEXT NOT NULL,
    retry_of TEXT,
    UNIQUE (owner_user_id, service_scope, request_key)
);

CREATE TABLE IF NOT EXISTS hub_gateway_archive (
    service TEXT NOT NULL CHECK(service IN ('oa','gitlab')),
    service_scope TEXT NOT NULL,
    owner_user_id TEXT NOT NULL,
    request_key TEXT NOT NULL,
    snapshot BLOB NOT NULL,
    captured_at TEXT NOT NULL,
    needs_review INTEGER NOT NULL CHECK(needs_review IN (0,1)),
    sealed_at TEXT,
    outcome TEXT CHECK(outcome IN ('APPLIED','NOT_APPLIED')),
    evidence_reference TEXT,
    reviewed_by TEXT,
    reviewed_at TEXT,
    PRIMARY KEY(service, service_scope, owner_user_id, request_key)
);

CREATE TABLE IF NOT EXISTS hub_knowledge_presets (
    owner_user_id TEXT NOT NULL REFERENCES hub_users(user_id) ON DELETE CASCADE,
    service_scope TEXT NOT NULL,
    preset_id TEXT NOT NULL,
    name TEXT NOT NULL,
    bases_json TEXT NOT NULL CHECK(json_valid(bases_json)),
    top_k INTEGER NOT NULL CHECK(top_k BETWEEN 1 AND 5),
    is_default INTEGER NOT NULL DEFAULT 0 CHECK(is_default IN (0, 1)),
    created_at TEXT NOT NULL,
    PRIMARY KEY (owner_user_id, service_scope, preset_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_knowledge_preset_default
ON hub_knowledge_presets(owner_user_id, service_scope) WHERE is_default = 1;

CREATE TABLE IF NOT EXISTS hub_jira_bookmarks (
    owner_user_id TEXT NOT NULL REFERENCES hub_users(user_id) ON DELETE CASCADE,
    service_scope TEXT NOT NULL,
    issue_key TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (owner_user_id, service_scope, issue_key)
);

CREATE TABLE IF NOT EXISTS hub_gitlab_favorites (
    owner_user_id TEXT NOT NULL REFERENCES hub_users(user_id) ON DELETE CASCADE,
    service_scope TEXT NOT NULL,
    project_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (owner_user_id, service_scope, project_id)
);

CREATE TABLE IF NOT EXISTS hub_enterprise_projects (
    project_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    active INTEGER NOT NULL CHECK(active IN (0, 1)),
    revision INTEGER NOT NULL CHECK(revision > 0),
    policy_epoch TEXT NOT NULL,
    connection_scope TEXT NOT NULL,
    resources_json TEXT NOT NULL CHECK(json_valid(resources_json)),
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS hub_enterprise_project_members (
    project_id TEXT NOT NULL REFERENCES hub_enterprise_projects(project_id),
    owner_user_id TEXT NOT NULL REFERENCES hub_users(user_id) ON DELETE CASCADE,
    membership_epoch TEXT NOT NULL,
    PRIMARY KEY (project_id, owner_user_id)
);
CREATE INDEX IF NOT EXISTS idx_enterprise_project_members_owner
    ON hub_enterprise_project_members(owner_user_id, project_id);

CREATE TABLE IF NOT EXISTS hub_delivery_role_config (
    project_id TEXT PRIMARY KEY REFERENCES hub_enterprise_projects(project_id),
    revision INTEGER NOT NULL CHECK(revision > 0)
);

CREATE TABLE IF NOT EXISTS hub_delivery_roles (
    project_id TEXT NOT NULL,
    owner_user_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('leader','product','engineering','qa')),
    grant_id TEXT NOT NULL,
    PRIMARY KEY(project_id, owner_user_id, role),
    FOREIGN KEY(project_id, owner_user_id)
        REFERENCES hub_enterprise_project_members(project_id, owner_user_id) ON DELETE CASCADE
);

CREATE TRIGGER IF NOT EXISTS revise_delivery_team_after_join
AFTER INSERT ON hub_enterprise_project_members
BEGIN
    INSERT INTO hub_delivery_role_config(project_id, revision) VALUES (NEW.project_id, 1)
    ON CONFLICT(project_id) DO UPDATE SET revision = revision + 1;
END;

CREATE TRIGGER IF NOT EXISTS revise_delivery_team_after_leave
AFTER DELETE ON hub_enterprise_project_members
BEGIN
    INSERT INTO hub_delivery_role_config(project_id, revision) VALUES (OLD.project_id, 1)
    ON CONFLICT(project_id) DO UPDATE SET revision = revision + 1;
END;

CREATE TABLE IF NOT EXISTS hub_delivery_work (
    work_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES hub_enterprise_projects(project_id),
    kind TEXT NOT NULL CHECK(kind IN ('delivery','quality','product','coordination')),
    title TEXT NOT NULL,
    brief TEXT NOT NULL,
    repository TEXT,
    target TEXT,
    created_by TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK(revision > 0),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_delivery_work_project
    ON hub_delivery_work(project_id, updated_at DESC, work_id DESC);

CREATE TABLE IF NOT EXISTS hub_delivery_stages (
    work_id TEXT NOT NULL REFERENCES hub_delivery_work(work_id) ON DELETE CASCADE,
    stage_key TEXT NOT NULL,
    position INTEGER NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('leader','product','engineering','qa')),
    requires_json TEXT NOT NULL CHECK(json_valid(requires_json)),
    assignee_id TEXT REFERENCES hub_users(user_id) ON DELETE SET NULL,
    state TEXT NOT NULL CHECK(state IN ('waiting','active','blocked','done')),
    completed_by TEXT,
    completed_grant TEXT,
    result_json TEXT CHECK(result_json IS NULL OR json_valid(result_json)),
    PRIMARY KEY(work_id, stage_key),
    UNIQUE(work_id, position)
);
CREATE INDEX IF NOT EXISTS idx_delivery_stage_assignee
    ON hub_delivery_stages(assignee_id, work_id);

CREATE TABLE IF NOT EXISTS hub_delivery_events (
    work_id TEXT NOT NULL REFERENCES hub_delivery_work(work_id) ON DELETE CASCADE,
    revision INTEGER NOT NULL CHECK(revision > 0),
    kind TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    actor_name TEXT NOT NULL,
    stage_key TEXT,
    reply_to INTEGER,
    text TEXT,
    detail_json TEXT NOT NULL CHECK(json_valid(detail_json)),
    created_at TEXT NOT NULL,
    PRIMARY KEY(work_id, revision),
    FOREIGN KEY(work_id, reply_to) REFERENCES hub_delivery_events(work_id, revision)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_delivery_group_request
    ON hub_delivery_events(work_id, actor_id, json_extract(detail_json, '$.request_id'))
    WHERE json_extract(detail_json, '$.request_id') IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_delivery_group_block
    ON hub_delivery_events(work_id, stage_key, revision DESC) WHERE kind = 'block';
CREATE UNIQUE INDEX IF NOT EXISTS idx_delivery_group_reminder
    ON hub_delivery_events(work_id, json_extract(detail_json, '$.block_revision'))
    WHERE kind = 'bot_reminder';

CREATE TABLE IF NOT EXISTS hub_delivery_group_files (
    work_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    filename TEXT NOT NULL,
    content BLOB NOT NULL,
    PRIMARY KEY(work_id, revision),
    FOREIGN KEY(work_id, revision) REFERENCES hub_delivery_events(work_id, revision) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS hub_delivery_group_mentions (
    work_id TEXT NOT NULL,
    user_id TEXT NOT NULL REFERENCES hub_users(user_id) ON DELETE CASCADE,
    revision INTEGER NOT NULL,
    PRIMARY KEY(work_id, user_id, revision),
    FOREIGN KEY(work_id, revision) REFERENCES hub_delivery_events(work_id, revision) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS hub_delivery_group_reads (
    work_id TEXT NOT NULL REFERENCES hub_delivery_work(work_id) ON DELETE CASCADE,
    user_id TEXT NOT NULL REFERENCES hub_users(user_id) ON DELETE CASCADE,
    revision INTEGER NOT NULL CHECK(revision > 0),
    PRIMARY KEY(work_id, user_id)
);

CREATE TABLE IF NOT EXISTS hub_delivery_subtasks (
    subtask_id TEXT PRIMARY KEY,
    work_id TEXT NOT NULL,
    source_revision INTEGER NOT NULL,
    depends_on TEXT REFERENCES hub_delivery_subtasks(subtask_id),
    role TEXT NOT NULL CHECK(role IN ('product','engineering','qa')),
    instruction TEXT NOT NULL,
    assignee_id TEXT REFERENCES hub_users(user_id) ON DELETE SET NULL,
    requested_by TEXT NOT NULL,
    membership_epoch TEXT NOT NULL,
    policy_epoch TEXT NOT NULL,
    token_version INTEGER NOT NULL,
    grants_json TEXT NOT NULL CHECK(json_valid(grants_json)),
    model_id TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('queued','running','blocked','delivered')),
    claim_id TEXT,
    lease_until TEXT,
    model_request_id TEXT,
    result_json TEXT CHECK(result_json IS NULL OR json_valid(result_json)),
    reason TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(work_id, source_revision) REFERENCES hub_delivery_events(work_id, revision) ON DELETE CASCADE,
    UNIQUE(work_id, source_revision, role)
);
CREATE INDEX IF NOT EXISTS idx_delivery_subtasks_state
    ON hub_delivery_subtasks(state, created_at, subtask_id);
CREATE INDEX IF NOT EXISTS idx_delivery_subtasks_work
    ON hub_delivery_subtasks(work_id, created_at DESC, subtask_id);
CREATE INDEX IF NOT EXISTS idx_delivery_subtasks_pending_assignee
    ON hub_delivery_subtasks(assignee_id, work_id) WHERE state <> 'delivered';

CREATE TABLE IF NOT EXISTS hub_delivery_test_runs (
    run_id TEXT PRIMARY KEY,
    subtask_id TEXT NOT NULL UNIQUE REFERENCES hub_delivery_subtasks(subtask_id) ON DELETE CASCADE,
    mode TEXT NOT NULL CHECK(mode IN ('change','verify')),
    asset_id TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    source_run TEXT REFERENCES hub_delivery_test_runs(run_id),
    file_path TEXT,
    first_line INTEGER,
    state TEXT NOT NULL,
    eac_endpoint TEXT,
    legacy_endpoint TEXT,
    submit_started INTEGER,
    observe_only INTEGER NOT NULL DEFAULT 0,
    handoff_approval_id TEXT,
    approval_id TEXT,
    repository_path TEXT,
    payload BLOB,
    evidence_json TEXT NOT NULL DEFAULT '{{}}' CHECK(json_valid(evidence_json)),
    reason TEXT,
    next_check INTEGER NOT NULL DEFAULT 0,
    deadline INTEGER,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_delivery_test_runs_state ON hub_delivery_test_runs(state, next_check);

CREATE TABLE IF NOT EXISTS hub_enterprise_project_sessions (
    session_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES hub_enterprise_projects(project_id),
    owner_user_id TEXT NOT NULL REFERENCES hub_users(user_id) ON DELETE CASCADE,
    membership_epoch TEXT NOT NULL,
    policy_epoch TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_enterprise_project_sessions_scope
    ON hub_enterprise_project_sessions(project_id, owner_user_id, membership_epoch, policy_epoch, created_at);

CREATE TABLE IF NOT EXISTS hub_enterprise_project_notes (
    project_id TEXT NOT NULL REFERENCES hub_enterprise_projects(project_id),
    owner_user_id TEXT NOT NULL REFERENCES hub_users(user_id) ON DELETE CASCADE,
    membership_epoch TEXT NOT NULL,
    policy_epoch TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    encrypted_note BLOB NOT NULL,
    revision INTEGER NOT NULL CHECK(revision > 0),
    PRIMARY KEY(project_id, owner_user_id, membership_epoch, policy_epoch, agent_id)
);

CREATE TABLE IF NOT EXISTS hub_enterprise_project_receipts (
    sequence INTEGER PRIMARY KEY,
    query_id TEXT NOT NULL UNIQUE,
    session_id TEXT NOT NULL REFERENCES hub_enterprise_project_sessions(session_id) ON DELETE CASCADE,
    status INTEGER NOT NULL,
    duration_ms INTEGER NOT NULL CHECK(duration_ms >= 0),
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_enterprise_project_receipts_session
    ON hub_enterprise_project_receipts(session_id, sequence DESC);

CREATE TABLE IF NOT EXISTS hub_enterprise_project_history (
    sequence INTEGER PRIMARY KEY,
    query_id TEXT NOT NULL UNIQUE,
    session_id TEXT NOT NULL REFERENCES hub_enterprise_project_sessions(session_id) ON DELETE CASCADE,
    ready INTEGER NOT NULL CHECK(ready IN (0, 1)),
    encrypted_payload BLOB NOT NULL,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL CHECK(expires_at > created_at)
);
CREATE INDEX IF NOT EXISTS idx_enterprise_project_history_session
    ON hub_enterprise_project_history(session_id, ready, created_at DESC, sequence DESC);
CREATE INDEX IF NOT EXISTS idx_enterprise_project_history_expiry
    ON hub_enterprise_project_history(expires_at);
CREATE INDEX IF NOT EXISTS idx_enterprise_project_history_created
    ON hub_enterprise_project_history(ready, created_at);

CREATE TABLE IF NOT EXISTS hub_enterprise_skills (
    skill_id TEXT PRIMARY KEY,
    revision INTEGER NOT NULL CHECK(revision > 0),
    draft_json TEXT NOT NULL CHECK(json_valid(draft_json)),
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS hub_enterprise_skill_versions (
    skill_id TEXT NOT NULL REFERENCES hub_enterprise_skills(skill_id),
    version INTEGER NOT NULL CHECK(version > 0),
    content_json TEXT NOT NULL CHECK(json_valid(content_json)),
    published_at TEXT NOT NULL,
    withdrawn_at TEXT,
    PRIMARY KEY(skill_id, version)
);

CREATE TRIGGER IF NOT EXISTS immutable_enterprise_skill_version
BEFORE UPDATE ON hub_enterprise_skill_versions
WHEN OLD.skill_id <> NEW.skill_id OR OLD.version <> NEW.version
    OR OLD.content_json <> NEW.content_json OR OLD.published_at <> NEW.published_at
    OR (OLD.withdrawn_at IS NOT NULL AND OLD.withdrawn_at IS NOT NEW.withdrawn_at)
BEGIN
    SELECT RAISE(ABORT, 'Published project skill versions are immutable');
END;

CREATE TABLE IF NOT EXISTS hub_enterprise_skill_grants (
    project_id TEXT NOT NULL REFERENCES hub_enterprise_projects(project_id),
    skill_id TEXT NOT NULL REFERENCES hub_enterprise_skills(skill_id),
    version INTEGER,
    grant_epoch TEXT NOT NULL,
    PRIMARY KEY(project_id, skill_id),
    FOREIGN KEY(skill_id, version) REFERENCES hub_enterprise_skill_versions(skill_id, version)
);
CREATE INDEX IF NOT EXISTS idx_enterprise_skill_grants_skill
    ON hub_enterprise_skill_grants(skill_id, project_id);

CREATE TABLE IF NOT EXISTS hub_enterprise_session_skills (
    session_id TEXT PRIMARY KEY REFERENCES hub_enterprise_project_sessions(session_id) ON DELETE CASCADE,
    skill_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    grant_epoch TEXT NOT NULL,
    FOREIGN KEY(skill_id, version) REFERENCES hub_enterprise_skill_versions(skill_id, version)
);
CREATE INDEX IF NOT EXISTS idx_enterprise_session_skills_version
    ON hub_enterprise_session_skills(skill_id, version, session_id);

CREATE TRIGGER IF NOT EXISTS delete_history_for_skill_grant
AFTER DELETE ON hub_enterprise_skill_grants
BEGIN
    DELETE FROM hub_enterprise_project_history WHERE session_id IN (
        SELECT s.session_id FROM hub_enterprise_project_sessions AS s
        JOIN hub_enterprise_session_skills AS k USING (session_id)
        WHERE s.project_id = OLD.project_id AND k.skill_id = OLD.skill_id
              AND k.grant_epoch = OLD.grant_epoch
    );
END;

CREATE TRIGGER IF NOT EXISTS delete_history_for_withdrawn_skill
AFTER UPDATE OF withdrawn_at ON hub_enterprise_skill_versions
WHEN OLD.withdrawn_at IS NULL AND NEW.withdrawn_at IS NOT NULL
BEGIN
    DELETE FROM hub_enterprise_project_history WHERE session_id IN (
        SELECT session_id FROM hub_enterprise_session_skills
        WHERE skill_id = OLD.skill_id AND version = OLD.version
    );
END;

CREATE TRIGGER IF NOT EXISTS delete_history_for_project_member
AFTER DELETE ON hub_enterprise_project_members
BEGIN
    DELETE FROM hub_enterprise_project_history WHERE session_id IN (
        SELECT session_id FROM hub_enterprise_project_sessions
        WHERE project_id = OLD.project_id AND owner_user_id = OLD.owner_user_id
    );
END;

CREATE TRIGGER IF NOT EXISTS delete_history_for_project_policy
AFTER UPDATE OF policy_epoch ON hub_enterprise_projects
WHEN OLD.policy_epoch <> NEW.policy_epoch
BEGIN
    DELETE FROM hub_enterprise_project_history WHERE session_id IN (
        SELECT session_id FROM hub_enterprise_project_sessions
        WHERE project_id = OLD.project_id
    );
END;

CREATE TABLE IF NOT EXISTS hub_support_cases (
    case_id TEXT PRIMARY KEY,
    owner_user_id TEXT NOT NULL REFERENCES hub_users(user_id) ON DELETE CASCADE,
    service TEXT NOT NULL,
    reason TEXT NOT NULL,
    query_id TEXT,
    state TEXT NOT NULL CHECK(state IN ('open', 'assigned', 'resolved', 'withdrawn')),
    assignee_user_id TEXT REFERENCES hub_users(user_id) ON DELETE SET NULL,
    resolution TEXT,
    revision INTEGER NOT NULL CHECK(revision >= 1),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_support_cases_owner
    ON hub_support_cases(owner_user_id, created_at DESC, case_id DESC);
CREATE INDEX IF NOT EXISTS idx_support_cases_owner_active
    ON hub_support_cases(owner_user_id) WHERE state IN ('open', 'assigned');
CREATE INDEX IF NOT EXISTS idx_support_cases_created
    ON hub_support_cases(created_at DESC, case_id DESC);

CREATE TABLE IF NOT EXISTS hub_support_case_events (
    case_id TEXT NOT NULL REFERENCES hub_support_cases(case_id) ON DELETE CASCADE,
    revision INTEGER NOT NULL,
    action TEXT NOT NULL,
    actor_role TEXT NOT NULL CHECK(actor_role IN ('employee', 'admin')),
    actor_user_id TEXT NOT NULL,
    resolution TEXT,
    occurred_at TEXT NOT NULL,
    PRIMARY KEY (case_id, revision)
);

CREATE TABLE IF NOT EXISTS hub_support_followups (
    case_id TEXT NOT NULL,
    request_revision INTEGER NOT NULL,
    prompt TEXT NOT NULL CHECK(prompt IN ('confirm_restored', 'retry_query', 'check_access')),
    requested_at TEXT NOT NULL,
    reply_revision INTEGER,
    answer TEXT CHECK(answer IN ('confirmed', 'still_affected', 'unable_to_check')),
    closed_revision INTEGER,
    PRIMARY KEY (case_id, request_revision),
    FOREIGN KEY (case_id, request_revision)
        REFERENCES hub_support_case_events(case_id, revision) ON DELETE CASCADE,
    CHECK((reply_revision IS NULL) = (answer IS NULL)),
    CHECK(reply_revision IS NULL OR closed_revision IS NULL)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_support_followup_pending
    ON hub_support_followups(case_id) WHERE reply_revision IS NULL AND closed_revision IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS idx_support_followup_reply
    ON hub_support_followups(case_id, reply_revision) WHERE reply_revision IS NOT NULL;

CREATE TABLE IF NOT EXISTS hub_support_reminders (
    case_id TEXT NOT NULL,
    request_revision INTEGER NOT NULL,
    sent_count INTEGER NOT NULL CHECK(sent_count BETWEEN 1 AND 3),
    last_sent_at TEXT NOT NULL,
    PRIMARY KEY (case_id, request_revision),
    FOREIGN KEY (case_id, request_revision)
        REFERENCES hub_support_followups(case_id, request_revision) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS hub_support_views (
    owner_user_id TEXT NOT NULL REFERENCES hub_users(user_id) ON DELETE CASCADE,
    scope TEXT NOT NULL CHECK(scope IN ('employee', 'admin')),
    view_id TEXT NOT NULL,
    name TEXT NOT NULL,
    name_key TEXT NOT NULL,
    filters_json TEXT NOT NULL CHECK(json_valid(filters_json) AND json_type(filters_json) = 'object'),
    revision INTEGER NOT NULL CHECK(revision >= 1),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (owner_user_id, scope, view_id),
    UNIQUE (owner_user_id, scope, name_key)
);

CREATE TABLE IF NOT EXISTS hub_support_notifications (
    notification_id INTEGER PRIMARY KEY AUTOINCREMENT,
    recipient_user_id TEXT NOT NULL REFERENCES hub_users(user_id) ON DELETE CASCADE,
    audience TEXT NOT NULL CHECK(audience IN ('employee', 'admin')),
    case_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    read_at TEXT,
    FOREIGN KEY (case_id, revision)
        REFERENCES hub_support_case_events(case_id, revision) ON DELETE CASCADE,
    UNIQUE (case_id, revision, recipient_user_id, audience)
);
CREATE INDEX IF NOT EXISTS idx_support_notice_recipient
    ON hub_support_notifications(recipient_user_id, audience, notification_id DESC);
CREATE INDEX IF NOT EXISTS idx_support_notice_unread
    ON hub_support_notifications(recipient_user_id, audience, notification_id DESC) WHERE read_at IS NULL;

CREATE TABLE IF NOT EXISTS hub_enterprise_check_snapshots (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_user_id TEXT NOT NULL REFERENCES hub_users(user_id) ON DELETE CASCADE,
    checked_at TEXT NOT NULL,
    checks_json TEXT NOT NULL CHECK(json_valid(checks_json))
);
CREATE INDEX IF NOT EXISTS idx_enterprise_check_owner
    ON hub_enterprise_check_snapshots(owner_user_id, checked_at DESC, sequence DESC);

CREATE INDEX IF NOT EXISTS idx_tenants_type_status
ON hub_tenants(tenant_type, status);
CREATE INDEX IF NOT EXISTS idx_runtimes_owner_created
ON runtimes(owner_user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_runtimes_tenant_created
ON runtimes(tenant_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_runtimes_observed_state
ON runtimes(observed_state);
CREATE INDEX IF NOT EXISTS idx_runtimes_provisioner
ON runtimes(provisioner);
CREATE INDEX IF NOT EXISTS idx_credentials_tenant_updated
ON tenant_credentials(tenant_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_created
ON hub_audit_events(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_actor_created
ON hub_audit_events(actor_user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_resource_created
ON hub_audit_events(resource_type, resource_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_extensions_namespace
ON hub_resource_extensions(namespace, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_oa_requests_owner
ON hub_oa_requests(owner_user_id, service_scope, sequence DESC);
CREATE INDEX IF NOT EXISTS idx_oa_requests_order
ON hub_oa_requests(owner_user_id, service_scope, order_id, sequence DESC);
"""

_REQUIRED_COLUMNS = {
    "hub_schema": {"key", "value"},
    "hub_tenants": {
        "tenant_id",
        "tenant_type",
        "profile_json",
        "config_json",
        "metadata_json",
        "revision",
        "deleted_at",
    },
    "hub_ad_identities": {"user_id", "object_guid"},
    "hub_users": {
        "user_id",
        "profile_json",
        "preferences_json",
        "metadata_json",
        "revision",
        "deleted_at",
    },
    "runtimes": {
        "runtime_id",
        "desired_state",
        "observed_state",
        "endpoint_json",
        "storage_json",
        "config_json",
        "status_json",
        "metadata_json",
        "revision",
        "deleted_at",
    },
    "tenant_credentials": {
        "credential_id",
        "encryption_scheme",
        "encryption_key_id",
        "secret_type",
        "metadata_json",
        "revision",
    },
    "hub_settings": {
        "key",
        "value_json",
        "schema_version",
        "metadata_json",
        "revision",
    },
    "hub_audit_events": {
        "event_id",
        "request_id",
        "correlation_id",
        "remote_address",
        "detail_json",
    },
    "hub_resource_extensions": {
        "resource_type",
        "resource_id",
        "namespace",
        "extension_key",
        "value_json",
        "schema_version",
        "revision",
    },
    "hub_oa_requests": {
        "sequence",
        "owner_user_id",
        "service_scope",
        "request_key",
        "order_id",
        "action",
        "expected_version",
        "encrypted_payload",
        "created_at",
    },
    "hub_gateway_archive": {
        "service",
        "service_scope",
        "owner_user_id",
        "request_key",
        "snapshot",
        "captured_at",
        "needs_review",
        "sealed_at",
        "outcome",
        "evidence_reference",
        "reviewed_by",
        "reviewed_at",
    },
    "hub_enterprise_projects": {
        "project_id", "name", "active", "revision", "policy_epoch",
        "connection_scope", "resources_json", "updated_at",
    },
    "hub_enterprise_project_members": {
        "project_id", "owner_user_id", "membership_epoch",
    },
    "hub_delivery_role_config": {"project_id", "revision"},
    "hub_delivery_roles": {"project_id", "owner_user_id", "role", "grant_id"},
    "hub_delivery_work": {
        "work_id", "project_id", "kind", "title", "brief", "repository",
        "target", "created_by", "revision", "created_at", "updated_at",
    },
    "hub_delivery_stages": {
        "work_id", "stage_key", "position", "role", "requires_json", "assignee_id",
        "state", "completed_by", "completed_grant", "result_json",
    },
    "hub_delivery_events": {
        "work_id", "revision", "kind", "actor_id", "actor_name", "stage_key",
        "reply_to", "text", "detail_json", "created_at",
    },
    "hub_delivery_group_files": {"work_id", "revision", "filename", "content"},
    "hub_delivery_group_mentions": {"work_id", "user_id", "revision"},
    "hub_delivery_group_reads": {"work_id", "user_id", "revision"},
    "hub_delivery_subtasks": {
        "subtask_id", "work_id", "source_revision", "depends_on", "role", "instruction",
        "assignee_id", "requested_by", "membership_epoch", "policy_epoch", "token_version",
        "grants_json", "model_id", "state", "claim_id", "lease_until", "model_request_id",
        "result_json", "reason", "created_at", "updated_at",
    },
    "hub_delivery_test_runs": {
        "run_id", "subtask_id", "mode", "asset_id", "request_hash", "source_run", "file_path",
        "first_line", "state", "approval_id", "repository_path", "payload", "evidence_json", "reason",
        "next_check", "deadline", "updated_at",
    },
    "hub_enterprise_project_sessions": {
        "session_id", "project_id", "owner_user_id", "membership_epoch",
        "policy_epoch", "agent_id", "title", "created_at",
    },
    "hub_enterprise_project_notes": {
        "project_id", "owner_user_id", "membership_epoch", "policy_epoch",
        "agent_id", "encrypted_note", "revision",
    },
    "hub_enterprise_project_receipts": {
        "sequence", "query_id", "session_id", "status", "duration_ms",
        "created_at",
    },
    "hub_enterprise_project_history": {
        "sequence", "query_id", "session_id", "ready", "encrypted_payload",
        "created_at", "expires_at",
    },
    "hub_enterprise_skills": {"skill_id", "revision", "draft_json", "updated_at"},
    "hub_enterprise_skill_versions": {
        "skill_id", "version", "content_json", "published_at", "withdrawn_at",
    },
    "hub_enterprise_skill_grants": {"project_id", "skill_id", "version", "grant_epoch"},
    "hub_enterprise_session_skills": {"session_id", "skill_id", "version", "grant_epoch"},
}
