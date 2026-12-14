# -*- coding: utf-8 -*-
"""Enterprise release checks and offline control-plane recovery."""

import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

from click.testing import CliRunner
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
import pytest

from qwenpaw.cli.hub_maintenance_cmd import hub_maintenance
from qwenpaw.hub.ad_auth import ActiveDirectory, DirectoryUnavailable
from qwenpaw.hub.auth import HubAuthService
from qwenpaw.hub.credentials import TenantCredentialVault
from qwenpaw.hub.model_service.api_models import ConnectionBody, ModelBody
from qwenpaw.hub.model_service.catalog import ModelCatalog
from qwenpaw.hub.model_service.storage import GovernanceStore
from qwenpaw.hub.models import RuntimeRecord, RuntimeStartPolicy, RuntimeState
from qwenpaw.hub.oa_requests import OA_REQUEST_CIPHER, OARequestStore
from qwenpaw.hub.registry import RuntimeRegistry


def test_enterprise_preflight_requires_readiness_and_hides_secrets(
    tmp_path,
    monkeypatch,
):
    secret = "super-private-fixture-marker"
    config = tmp_path / "hub.yaml"
    config.write_text(
        "version: 1\ncontrol_plane:\n  public_base_url: https://hub.example.test\n",
    )
    key = tmp_path / "key.pem"
    key.write_bytes(
        rsa.generate_private_key(
            public_exponent=65537,
            key_size=2048,
        ).private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )
    password = tmp_path / "reader"
    password.write_text(secret)
    akb_key = tmp_path / "akb"
    akb_key.write_text(secret)
    access = tmp_path / "enterprise.json"
    setup = {
        "issuer": "https://hub.example.test/identity",
        "instance": "fixture",
        "signing_key_file": str(key),
        "knowledge": {
            "origin": "https://akb.example.test",
            "audience": "akb",
            "api_key_file": str(akb_key),
        },
        "chat_tools_enabled": True,
    }
    access.write_text(json.dumps(setup))
    root = tmp_path / "hub"
    monkeypatch.setenv("QWENPAW_HUB_DIR", str(root))
    monkeypatch.setenv("QWENPAW_HUB_AD_URL", "ldaps://dc.example.test")
    monkeypatch.setenv(
        "QWENPAW_HUB_AD_ADMIN_GROUP_DN",
        "CN=Admins,DC=example,DC=test",
    )
    monkeypatch.setenv("QWENPAW_HUB_AD_BASE_DN", "DC=example,DC=test")
    monkeypatch.setenv("QWENPAW_HUB_AD_READER_UPN", "reader@example.test")
    monkeypatch.setenv("QWENPAW_HUB_AD_READER_PASSWORD_FILE", str(password))
    monkeypatch.setenv("QWENPAW_HUB_ENTERPRISE_CONFIG_FILE", str(access))

    def probe_fails():
        raise DirectoryUnavailable(secret)

    monkeypatch.setattr(ActiveDirectory, "probe_session_reader", probe_fails)
    runner = CliRunner()
    check = ["check", "--config", str(config)]
    result = runner.invoke(hub_maintenance, check)
    assert result.exit_code == 1
    assert [item["code"] for item in json.loads(result.output)["issues"]] == [
        "CHAT_MODEL_REQUIRED",
    ]
    assert not root.exists()
    access.write_text(json.dumps({**setup, "chat_model_id": "a" * 32}))
    result = runner.invoke(hub_maintenance, [*check, "--probe-directory"])
    assert result.exit_code == 1 and secret not in result.output
    assert {item["code"] for item in json.loads(result.output)["issues"]} == {
        "DIRECTORY_PROBE_FAILED",
        "CHAT_MODEL_UNAVAILABLE",
    }
    assert not root.exists()
    database = root / "control.db"
    catalog = ModelCatalog(
        GovernanceStore(database),
        TenantCredentialVault(database, root / "secrets/.vault_key"),
    )
    connection = catalog.save_connection(
        ConnectionBody(
            name="Approved",
            base_url="https://model.example.test",
            quota_scope="test",
            api_key=secret,
        ),
    )
    model = catalog.save_model(
        ModelBody(
            connection_id=connection["id"],
            upstream_model="test",
            name="Approved",
        ),
    )
    access.write_text(json.dumps({**setup, "chat_model_id": model["id"]}))
    monkeypatch.setattr(ActiveDirectory, "probe_session_reader", lambda: None)
    result = runner.invoke(hub_maintenance, [*check, "--probe-directory"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {
        "configuration_ready": True,
        "directory_probe": "passed",
        "services": ["knowledge"],
        "chat_model_policy": "managed",
        "issues": [],
    }
    config.write_text(f"version: 1\ninvalid_field: {secret}\n")
    report = runner.invoke(hub_maintenance, check)
    assert report.exit_code == 1 and "HUB_CONFIG_INVALID" in report.output
    assert secret not in report.output


def test_control_recovery_preserves_data_and_rotates_access(
    tmp_path,
    monkeypatch,
):
    root = tmp_path / "source"
    database = root / "control.db"
    key_path = Path("secrets/.vault_key")
    monkeypatch.setenv("QWENPAW_HUB_DIR", str(root))
    source_vault = TenantCredentialVault(database, root / key_path)
    source_auth = HubAuthService(database, source_vault)
    employee = source_auth.initialize_admin("owner", "fixture-secret-password")
    user_token = source_auth.create_token(employee)
    runtime_dir = root / "runtimes/person"
    registry = RuntimeRegistry(database)
    record = registry.create(
        RuntimeRecord(
            runtime_id="person",
            tenant_id="tenant-person",
            owner_user_id=employee.user_id,
            provisioner="local",
            host="127.0.0.1",
            port=45601,
            pid=123,
            state=RuntimeState.RUNNING,
            desired_state=RuntimeState.RUNNING,
            working_dir=runtime_dir / "working",
            secret_dir=runtime_dir / "secrets",
            backup_dir=runtime_dir / "backups",
            log_file=runtime_dir / "logs/app.log",
        ),
    )
    source_catalog = ModelCatalog(GovernanceStore(database), source_vault)
    model_token = source_catalog.issue_token(record)
    internal_token = source_vault.get_or_create_runtime_secret(
        tenant_id=record.tenant_id,
        runtime_id=record.runtime_id,
        name="QWENPAW_RUNTIME_INTERNAL_TOKEN",
    )
    standalone_cipher = Fernet(
        source_vault.get_or_create_system_secret(OA_REQUEST_CIPHER).encode(),
    )
    request = {
        "request_key": str(uuid4()),
        "asset_id": "OA-4",
        "action": "COMPLETE",
        "expected_version": 1,
        "comment": "encrypted fixture comment",
    }
    assert OARequestStore(database, standalone_cipher, "oa").save(
        employee.user_id,
        request,
    )

    runner = CliRunner()
    snapshot = tmp_path / "snapshot"
    restore = tmp_path / "restore"
    take = runner.invoke(hub_maintenance, ["backup", str(snapshot)])
    assert take.exit_code == 0, take.output
    assert (snapshot / "control.db").stat().st_size > 0
    assert (
        b"encrypted fixture comment"
        not in (snapshot / "control.db").read_bytes()
    )
    if os.name == "posix":
        assert (snapshot / "vault.key").stat().st_mode & 0o077 == 0
    assert (
        runner.invoke(hub_maintenance, ["verify", str(snapshot)]).exit_code
        == 0
    )
    recovered = runner.invoke(
        hub_maintenance,
        ["restore", str(snapshot), str(restore)],
    )
    assert recovered.exit_code == 0, recovered.output
    assert (
        runner.invoke(
            hub_maintenance,
            ["restore", str(snapshot), str(root)],
        ).exit_code
        != 0
    )
    assert source_auth.verify_token(user_token) == employee
    assert registry.get(record.runtime_id).state is RuntimeState.RUNNING

    restored_database = restore / "control.db"
    restored_vault = TenantCredentialVault(
        restored_database,
        restore / key_path,
    )
    restored_auth = HubAuthService(restored_database, restored_vault)
    assert restored_auth.verify_token(user_token) is None
    _, new_token = restored_auth.authenticate(
        "owner",
        "fixture-secret-password",
    )
    assert restored_auth.verify_token(new_token).user_id == employee.user_id
    with pytest.raises(PermissionError):
        ModelCatalog(
            GovernanceStore(restored_database),
            restored_vault,
        ).authenticate(model_token)
    assert (
        restored_vault.get_or_create_runtime_secret(
            tenant_id=record.tenant_id,
            runtime_id=record.runtime_id,
            name="QWENPAW_RUNTIME_INTERNAL_TOKEN",
        )
        != internal_token
    )
    restored_record = RuntimeRegistry(restored_database).get(record.runtime_id)
    assert (
        restored_record.state
        is restored_record.desired_state
        is RuntimeState.STOPPED
    )
    assert restored_record.start_policy is RuntimeStartPolicy.ADMIN_ONLY
    assert restored_record.pid is None and restored_record.port == 0
    assert restored_record.working_dir == restore / "runtimes/person/working"
    restored_requests = OARequestStore(
        restored_database,
        standalone_cipher,
        "oa",
    )
    assert (
        restored_requests.get(employee.user_id, request["request_key"])
        == request
    )

    key = snapshot / "vault.key"
    key.write_bytes(Fernet.generate_key())
    assert (
        runner.invoke(hub_maintenance, ["verify", str(snapshot)]).exit_code
        != 0
    )
    # A matching checksum alone cannot pair a different vault key with the DB.
    manifest_path = snapshot / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["sha256"]["vault.key"] = hashlib.sha256(
        key.read_bytes(),
    ).hexdigest()
    manifest_path.write_text(json.dumps(manifest))
    failed_root = tmp_path / "failed"
    assert (
        runner.invoke(
            hub_maintenance,
            ["restore", str(snapshot), str(failed_root)],
        ).exit_code
        != 0
    )
    assert not failed_root.exists()
