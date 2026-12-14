# -*- coding: utf-8 -*-
"""Read-only deployment checks and recoverable Hub control snapshots."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from .ad_auth import ActiveDirectory, DirectoryUnavailable
from .config import HubConfig, load_hub_config
from .credentials import _SYSTEM_SCOPE, _SYSTEM_TENANT_ID
from .database import _SCHEMA_GENERATION, _is_current_generation, utc_now
from .oa_requests import OA_REQUEST_CIPHER, OARequestDataError, OARequestStore
from .enterprise_projects import PROJECT_NOTE_CIPHER, open_project_note
from .oidc_auth import OidcLogin, OidcUnavailable
from .project_history import HISTORY_WITH_SCOPE, PROJECT_HISTORY_CIPHER, open_history
from .project_skills import SkillDefinition

_DATABASE = "control.db"
_KEY = "vault.key"
_ROOT_KEY = Path("secrets/.vault_key")
_MANIFEST = "manifest.json"
_FILES = (_DATABASE, _KEY)
_FORMAT = "qwenpaw-hub-control-v1"


class MaintenanceError(RuntimeError):
    """An operator-facing error without underlying paths or secret data."""


def _read_database(path: Path, *, snapshot: bool = False):
    uri = f"{path.resolve().as_uri()}?mode=ro"
    if snapshot:
        uri += "&immutable=1"
    db = sqlite3.connect(uri, uri=True)
    db.row_factory = sqlite3.Row
    return closing(db)


def check_deployment(
    root: Path,
    config_path: Path | None,
    *,
    probe_directory: bool = False,
    probe_oidc: bool = False,
) -> dict:
    """Check the enterprise profile without initializing the Hub or runtimes."""
    from .enterprise import EnterpriseAccess

    issues = []
    database = root / _DATABASE
    public_url = None

    def issue(code: str, message: str) -> None:
        issues.append({"code": code, "message": message})

    try:
        config = load_hub_config(config_path)
        if config_path is None and database.is_file():
            with _read_database(database) as db:
                row = db.execute(
                    "SELECT value_json FROM hub_settings WHERE key = ?",
                    ("hub_config",),
                ).fetchone()
                if row is not None:
                    config = HubConfig.model_validate_json(row[0])
        public_url = config.control_plane.public_base_url
        if not public_url or not public_url.startswith("https://"):
            issue(
                "PUBLIC_HTTPS_REQUIRED",
                "Set control_plane.public_base_url to the external HTTPS URL.",
            )
    except (OSError, ValueError, sqlite3.Error):
        issue(
            "HUB_CONFIG_INVALID",
            "Load a valid Hub YAML or persisted configuration.",
        )

    directory_connected = False
    try:
        ActiveDirectory.validate_public_configuration()
        if not ActiveDirectory.session_checks_enabled():
            issue(
                "DIRECTORY_READER_REQUIRED",
                "Configure the AD session reader UPN and password file.",
            )
        elif probe_directory:
            ActiveDirectory.probe_session_reader()
            directory_connected = True
    except ValueError:
        issue(
            "DIRECTORY_CONFIG_INVALID",
            "Check LDAPS, the base DN, administrator group and reader settings.",
        )
    except DirectoryUnavailable:
        issue(
            "DIRECTORY_PROBE_FAILED",
            "The LDAPS session reader could not read the configured directory.",
        )

    oidc_status = {}
    try:
        oidc = OidcLogin.from_environment(public_url)
    except ValueError:
        issue(
            "OIDC_CONFIG_INVALID",
            "Check the OIDC provider configuration, HTTPS URL and AD reader.",
        )
    else:
        if oidc is not None:
            result = "skipped"
            if probe_oidc:
                try:
                    asyncio.run(oidc.probe())
                    result = "passed"
                except OidcUnavailable:
                    issue(
                        "OIDC_KEYS_UNAVAILABLE",
                        "The configured OIDC key endpoint did not return a usable signing key.",
                    )
                    result = "failed"
            oidc_status["oidc"] = {
                "password_login_enabled": oidc.settings.password_login_enabled,
                "key_probe": result,
            }
        elif probe_oidc:
            issue(
                "OIDC_CONFIG_REQUIRED",
                "Set QWENPAW_HUB_OIDC_CONFIG_FILE to probe enterprise SSO.",
            )

    services = []
    model_policy = "disabled"
    history_policy = {}
    skill_policy = {}
    try:
        access = EnterpriseAccess.from_environment()
    except (OSError, ValueError, TypeError):
        issue(
            "ENTERPRISE_CONFIG_INVALID",
            "Check the enterprise config, service URLs, TLS CA and key files.",
        )
    else:
        if access is None:
            issue(
                "ENTERPRISE_CONFIG_REQUIRED",
                "Set QWENPAW_HUB_ENTERPRISE_CONFIG_FILE.",
            )
        else:
            services = sorted(
                set(access.endpoints)
                | ({"knowledge"} if access.knowledge else set()),
            )
            if access.settings.project_history_enabled:
                history_policy["project_history"] = {
                    "retention_days": access.settings.project_history_retention_days,
                }
            if access.settings.project_skills_enabled:
                skill_policy["project_skills"] = {"enabled": True}
            if access.settings.chat_tools_enabled:
                model_id = access.settings.chat_model_id
                model_policy = "managed" if model_id else "agent"
                if model_id is None:
                    issue(
                        "CHAT_MODEL_REQUIRED",
                        "Set chat_model_id to the approved organization model ID.",
                    )
                elif not _enabled_model(database, model_id):
                    issue(
                        "CHAT_MODEL_UNAVAILABLE",
                        "Publish the approved model and enable its connection in the Hub.",
                    )
    return {
        "configuration_ready": not issues,
        "directory_probe": (
            "passed"
            if directory_connected
            else "failed"
            if probe_directory
            else "skipped"
        ),
        "services": services,
        "chat_model_policy": model_policy,
        **history_policy,
        **skill_policy,
        **oidc_status,
        "issues": issues,
    }


def _enabled_model(database: Path, model_id: str) -> bool:
    try:
        with _read_database(database) as db:
            row = db.execute(
                "SELECT m.value_json, c.value_json FROM hub_managed_models AS m "
                "JOIN hub_model_connections AS c ON c.id = m.connection_id "
                "WHERE m.id = ?",
                (model_id,),
            ).fetchone()
            if row is None:
                return False
            model, connection = (json.loads(value) for value in row)
            return bool(
                connection["enabled"]
                and model["enabled"]
                and (model["all_members"] or model["user_ids"])
                and model.get("supports_tool_calling") is not False,
            )
    except (OSError, ValueError, sqlite3.Error, TypeError, KeyError):
        return False


@contextmanager
def _new_directory(directory: Path):
    try:
        directory.mkdir(mode=0o700)
    except OSError as error:
        raise MaintenanceError(
            "The destination must be a new directory with an existing parent.",
        ) from error
    try:
        yield
    except BaseException:
        shutil.rmtree(directory)
        raise


def _private_file(path: Path):
    return os.fdopen(
        os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
        "wb",
    )


def _copy_private(source: Path, destination: Path) -> None:
    with source.open("rb") as incoming, _private_file(destination) as outgoing:
        shutil.copyfileobj(incoming, outgoing)


def _digest(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        raise MaintenanceError(
            "A required snapshot file is missing or invalid.",
        )
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _validate_control(database: Path, key_file: Path) -> None:
    with _read_database(database, snapshot=True) as db:
        if not _is_current_generation(db):
            raise MaintenanceError(
                "The Hub snapshot database schema is unsupported.",
            )
        if db.execute("PRAGMA quick_check").fetchall()[0][0] != "ok":
            raise MaintenanceError(
                "The Hub snapshot database failed integrity checks.",
            )
        if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise MaintenanceError(
                "The Hub snapshot database contains invalid references.",
            )
        cipher = Fernet(key_file.read_bytes().strip())
        oa_cipher = None
        project_cipher = None
        history_cipher = None
        for row in db.execute(
            "SELECT tenant_id, scope, credential_name, encrypted_value FROM tenant_credentials",
        ):
            value = cipher.decrypt(row["encrypted_value"].encode("ascii"))
            if row["tenant_id"] == _SYSTEM_TENANT_ID and row["scope"] == _SYSTEM_SCOPE:
                if row["credential_name"] == OA_REQUEST_CIPHER:
                    oa_cipher = Fernet(value)
                elif row["credential_name"] == PROJECT_NOTE_CIPHER:
                    project_cipher = Fernet(value)
                elif row["credential_name"] == PROJECT_HISTORY_CIPHER:
                    history_cipher = Fernet(value)
        for row in db.execute(
            "SELECT owner_user_id, service_scope, request_key, encrypted_payload "
            "FROM hub_oa_requests",
        ):
            if oa_cipher is None:
                raise MaintenanceError(
                    "The snapshot is missing its OA encryption key.",
                )
            store = OARequestStore(database, oa_cipher, row["service_scope"])
            store._open(
                (
                    row["owner_user_id"],
                    row["service_scope"],
                    row["request_key"],
                ),
                row["encrypted_payload"],
            )
        if _has_table(db, "hub_enterprise_project_notes"):
            for row in db.execute("SELECT * FROM hub_enterprise_project_notes"):
                if project_cipher is None:
                    raise MaintenanceError("The snapshot is missing its project note encryption key.")
                open_project_note(project_cipher, row)
        if _has_table(db, "hub_enterprise_project_history"):
            for row in db.execute(HISTORY_WITH_SCOPE):
                if history_cipher is None:
                    raise MaintenanceError("The snapshot is missing its project history encryption key.")
                open_history(history_cipher, row)
        if _has_table(db, "hub_enterprise_skills"):
            for row in db.execute("SELECT draft_json FROM hub_enterprise_skills"):
                SkillDefinition.model_validate_json(row[0])
        if _has_table(db, "hub_enterprise_skill_versions"):
            for row in db.execute("SELECT content_json FROM hub_enterprise_skill_versions"):
                SkillDefinition.model_validate_json(row[0])


def backup_control(root: Path, destination: Path) -> None:
    """Copy SQLite consistently, pair it with the vault key, and verify it."""
    database = destination / _DATABASE
    try:
        with _new_directory(destination):
            _copy_private(root / _ROOT_KEY, destination / _KEY)
            with _private_file(database):
                pass
            with (
                _read_database(root / _DATABASE) as source,
                closing(
                    sqlite3.connect(database),
                ) as snapshot,
            ):
                source.backup(snapshot)
                snapshot.execute("PRAGMA journal_mode = DELETE")
            manifest = {
                "format": _FORMAT,
                "schema": _SCHEMA_GENERATION,
                "source_root": str(root.resolve()),
                "created_at": utc_now(),
                "sha256": {
                    name: _digest(destination / name) for name in _FILES
                },
            }
            with _private_file(destination / _MANIFEST) as output:
                output.write(
                    (json.dumps(manifest, indent=2) + "\n").encode("utf-8"),
                )
            verify_control(destination)
    except (OSError, sqlite3.Error) as error:
        raise MaintenanceError(
            "The control database or vault key could not be backed up.",
        ) from error


def verify_control(snapshot: Path) -> dict:
    """Verify the paired snapshot without starting Hub or modifying the files."""
    try:
        manifest_path = snapshot / _MANIFEST
        if manifest_path.is_symlink() or not manifest_path.is_file():
            raise MaintenanceError(
                "The snapshot manifest is missing or invalid.",
            )
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if (
            manifest["format"] != _FORMAT
            or manifest["schema"] != _SCHEMA_GENERATION
            or not Path(manifest["source_root"]).is_absolute()
            or set(manifest["sha256"]) != set(_FILES)
        ):
            raise MaintenanceError(
                "The snapshot manifest has an unsupported format.",
            )
        _check_hashes(snapshot / _DATABASE, snapshot / _KEY, manifest)
        _validate_control(snapshot / _DATABASE, snapshot / _KEY)
    except (
        ValueError,
        TypeError,
        KeyError,
        OSError,
        sqlite3.Error,
        InvalidToken,
        OARequestDataError,
    ) as error:
        raise MaintenanceError(
            "The snapshot database, vault key or manifest could not be verified.",
        ) from error
    return manifest


def _check_hashes(database: Path, key: Path, manifest: dict) -> None:
    if any(
        _digest(path) != manifest["sha256"][name]
        for name, path in ((_DATABASE, database), (_KEY, key))
    ):
        raise MaintenanceError("A snapshot checksum does not match.")


def _has_table(db: sqlite3.Connection, table: str) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = ?",
            (table,),
        ).fetchone()
        is not None
    )


def _reset_control(database: Path, old_root: Path, new_root: Path) -> None:
    with closing(sqlite3.connect(database)) as db, db:
        # Rotate control credentials even if the snapshot predates a prior logout.
        db.execute(
            "DELETE FROM tenant_credentials WHERE tenant_id = ? AND "
            "((scope = ? AND credential_name = 'TOKEN_SIGNING_SECRET') "
            "OR (scope LIKE 'runtime-control:%' AND credential_name = 'QWENPAW_RUNTIME_INTERNAL_TOKEN'))",
            (_SYSTEM_TENANT_ID, _SYSTEM_SCOPE),
        )
        if _has_table(db, "hub_model_runtime_tokens"):
            db.execute("DELETE FROM hub_model_runtime_tokens")
        now = utc_now()
        if _has_table(db, "hub_enterprise_project_history"):
            db.execute("DELETE FROM hub_enterprise_project_history")
        if _has_table(db, "hub_enterprise_skill_grants"):
            db.execute("DELETE FROM hub_enterprise_skill_grants")
        if _has_table(db, "hub_enterprise_skill_versions"):
            db.execute(
                "UPDATE hub_enterprise_skill_versions SET withdrawn_at = ? WHERE withdrawn_at IS NULL", (now,),
            )
            db.execute(
                "UPDATE hub_enterprise_skills SET revision = revision + 1, updated_at = ?", (now,),
            )
        if _has_table(db, "hub_delivery_roles"):
            db.execute("DELETE FROM hub_delivery_roles")
            db.execute("UPDATE hub_delivery_role_config SET revision = revision + 1")
        if _has_table(db, "hub_delivery_subtasks"):
            db.execute(
                "UPDATE hub_delivery_subtasks SET state = 'blocked', reason = 'interrupted', "
                "claim_id = NULL, lease_until = NULL, updated_at = ? WHERE state IN ('queued', 'running')",
                (now,),
            )
        if _has_table(db, "hub_delivery_test_runs"):
            db.execute(
                "UPDATE hub_delivery_test_runs SET state = 'blocked', reason = 'interrupted', "
                "payload = NULL, updated_at = ? WHERE state IN ('preparing', 'submit', 'approval', 'pipeline')",
                (now,),
            )
        if _has_table(db, "hub_enterprise_projects"):
            # A snapshot may predate a policy change or employee revocation.
            db.execute(
                "UPDATE hub_enterprise_projects SET active = 0, revision = revision + 1, "
                "policy_epoch = lower(hex(randomblob(16))), updated_at = ?",
                (now,),
            )
        if _has_table(db, "hub_invites"):
            db.execute(
                "UPDATE hub_invites SET revoked_at = ? WHERE revoked_at IS NULL AND redeemed_by IS NULL",
                (now,),
            )
        db.execute(
            "UPDATE hub_users SET token_version = token_version + 1, "
            "revision = revision + 1, updated_at = ?",
            (now,),
        )
        for runtime_id, value in db.execute(
            "SELECT runtime_id, storage_json FROM runtimes WHERE deleted_at IS NULL",
        ).fetchall():
            storage = json.loads(value)
            old_runtime = old_root / "runtimes" / runtime_id
            if Path(runtime_id).name != runtime_id or runtime_id in (
                ".",
                "..",
            ):
                raise MaintenanceError(
                    "The snapshot contains an invalid runtime identifier.",
                )
            for name in (
                "working_dir",
                "secret_dir",
                "backup_dir",
                "log_file",
            ):
                saved_path = Path(storage[name])
                if ".." in saved_path.parts or not saved_path.is_relative_to(
                    old_runtime,
                ):
                    raise MaintenanceError(
                        "A runtime uses storage outside its managed Hub directory.",
                    )
                storage[name] = str(
                    new_root / saved_path.relative_to(old_root),
                )
            db.execute(
                "UPDATE runtimes SET storage_json = ?, desired_state = 'stopped', "
                "observed_state = 'stopped', revision = revision + 1, "
                "updated_at = ?, observed_at = ?, "
                "endpoint_json = json_set(endpoint_json, '$.host', '127.0.0.1', '$.port', 0), "
                "config_json = json_set(config_json, '$.start_policy', 'admin_only'), "
                "status_json = json_set(status_json, '$.pid', NULL, '$.last_error', NULL), "
                "metadata_json = json_remove(metadata_json, '$.values.docker.container_id', "
                "'$.values.docker.image_id', '$.values.docker.image_digests', '$.values.docker.boundary_mode') "
                "WHERE runtime_id = ?",
                (json.dumps(storage), now, now, runtime_id),
            )


def restore_control(snapshot: Path, new_root: Path) -> None:
    """Recover a verified snapshot into a new root for an offline cutover."""
    manifest = verify_control(snapshot)
    try:
        with _new_directory(new_root):
            database = new_root / _DATABASE
            key = new_root / _ROOT_KEY
            key.parent.mkdir(mode=0o700)
            _copy_private(snapshot / _DATABASE, database)
            _copy_private(snapshot / _KEY, key)
            _check_hashes(database, key, manifest)
            _reset_control(
                database,
                Path(manifest["source_root"]),
                new_root.resolve(),
            )
            _validate_control(database, key)
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError) as error:
        raise MaintenanceError(
            "The snapshot could not be restored to the new Hub root.",
        ) from error
