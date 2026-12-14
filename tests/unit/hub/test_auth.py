# -*- coding: utf-8 -*-
"""Tests for QwenPaw Hub users, roles, and token invalidation."""

import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest

from qwenpaw.hub.ad_auth import DirectoryIdentity
from qwenpaw.hub.auth import HubAuthService, HubDatabaseBusyError
from qwenpaw.hub.credentials import TenantCredentialVault


def _auth_service(tmp_path: Path) -> HubAuthService:
    database = tmp_path / "control.db"
    vault = TenantCredentialVault(database, tmp_path / ".vault_key")
    return HubAuthService(database, vault)


def test_first_registration_bootstraps_admin_and_closes_registration(
    tmp_path: Path,
) -> None:
    auth = _auth_service(tmp_path)

    admin, token = auth.register("owner", "safe-password")

    assert admin.role == "admin"
    assert auth.has_enabled_admin() is True
    assert auth.verify_token(token) == admin
    assert auth.status()["registration_enabled"] is False
    with sqlite3.connect(tmp_path / "control.db") as connection:
        tenant = connection.execute(
            "SELECT tenant_type FROM hub_tenants WHERE tenant_id = ?",
            (f"personal-{admin.user_id}",),
        ).fetchone()
    assert tenant == ("personal",)
    with patch.object(auth, "_hash_password") as hash_password:
        with pytest.raises(PermissionError, match="Registration is disabled"):
            auth.register("second", "safe-password")
    hash_password.assert_not_called()


def test_local_initialization_creates_first_admin(tmp_path: Path) -> None:
    auth = _auth_service(tmp_path)

    admin = auth.initialize_admin("owner", "safe-password")

    assert admin.role == "admin"
    authenticated, _ = auth.authenticate("owner", "safe-password")
    assert authenticated.user_id == admin.user_id


def test_local_initialization_rejects_existing_users(tmp_path: Path) -> None:
    auth = _auth_service(tmp_path)
    auth.register("owner", "safe-password")

    with pytest.raises(PermissionError, match="already initialized"):
        auth.initialize_admin("second", "safe-password")


def test_admin_initialization_is_atomic_across_services(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    services = (_auth_service(tmp_path), _auth_service(tmp_path))
    hash_barrier = threading.Barrier(2)

    def synchronized_hash(password: str, salt: bytes) -> str:
        del password, salt
        hash_barrier.wait(timeout=3)
        return "prepared-password-hash"

    monkeypatch.setattr(
        HubAuthService,
        "_hash_password",
        staticmethod(synchronized_hash),
    )

    def initialize(index: int) -> object:
        try:
            return services[index].initialize_admin(
                f"owner-{index}",
                "safe-password",
            )
        except PermissionError as exc:
            return exc

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(initialize, range(2)))

    created = [
        result for result in results if not isinstance(result, Exception)
    ]
    rejected = [result for result in results if isinstance(result, Exception)]
    assert len(created) == 1
    assert len(rejected) == 1
    assert services[0].user_count() == 1


def test_admin_initialization_reports_busy_database(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    auth = _auth_service(tmp_path)
    holder = sqlite3.connect(auth.database_path)
    holder.execute("BEGIN IMMEDIATE")

    def connect_without_wait() -> sqlite3.Connection:
        connection = sqlite3.connect(auth.database_path, timeout=0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 0")
        return connection

    monkeypatch.setattr(auth, "_connect", connect_without_wait)
    try:
        with pytest.raises(HubDatabaseBusyError, match="retry shortly"):
            auth.initialize_admin("owner", "safe-password")
    finally:
        holder.rollback()
        holder.close()


def test_role_or_disabled_change_invalidates_existing_token(
    tmp_path: Path,
) -> None:
    auth = _auth_service(tmp_path)
    auth.register("owner", "safe-password")
    user = auth.create_user(
        username="member",
        password="safe-password",
    )
    _, token = auth.authenticate("member", "safe-password")

    updated = auth.update_user(user.user_id, role="admin")

    assert updated.role == "admin"
    assert auth.verify_token(token) is None


def test_last_active_admin_cannot_be_disabled_or_demoted(
    tmp_path: Path,
) -> None:
    auth = _auth_service(tmp_path)
    admin, _ = auth.register("owner", "safe-password")

    with pytest.raises(ValueError, match="last active administrator"):
        auth.update_user(admin.user_id, disabled=True)
    with pytest.raises(ValueError, match="last active administrator"):
        auth.update_user(admin.user_id, role="user")


def test_administrator_cannot_change_own_authorization(
    tmp_path: Path,
) -> None:
    auth = _auth_service(tmp_path)
    owner, _ = auth.register("owner", "safe-password")
    second = auth.create_user(
        username="second-admin",
        password="safe-password",
        role="admin",
    )

    with pytest.raises(ValueError, match="cannot change their own"):
        auth.update_user(
            owner.user_id,
            role="user",
            actor_user_id=owner.user_id,
        )
    with pytest.raises(ValueError, match="cannot change their own"):
        auth.update_user(
            owner.user_id,
            disabled=True,
            actor_user_id=owner.user_id,
        )

    updated = auth.update_user(
        second.user_id,
        role="user",
        actor_user_id=owner.user_id,
    )
    assert updated.role == "user"
    assert auth.get_user(owner.user_id) == owner


def test_user_pages_filter_without_loading_all_accounts(
    tmp_path: Path,
) -> None:
    auth = _auth_service(tmp_path)
    auth.register("owner", "safe-password")
    for index in range(5):
        auth.create_user(
            username=f"member-{index}",
            password="safe-password",
            role="admin" if index == 4 else "user",
        )

    users, total = auth.list_users_page(page=2, page_size=2)
    admins, admin_total = auth.list_users_page(
        page=1,
        page_size=10,
        query="member",
        role="admin",
    )

    assert total == 6
    assert len(users) == 2
    assert admin_total == 1
    assert admins[0].username == "member-4"


def test_users_are_loaded_in_one_batch(tmp_path: Path) -> None:
    auth = _auth_service(tmp_path)
    owner, _ = auth.register("owner", "safe-password")
    member = auth.create_user(
        username="member",
        password="safe-password",
    )

    users = auth.get_users(
        {owner.user_id, member.user_id, "missing-user"},
    )

    assert users == {
        owner.user_id: owner,
        member.user_id: member,
    }
    assert users[owner.user_id].role == "admin"


def test_change_password_rotates_token_and_preserves_username(
    tmp_path: Path,
) -> None:
    auth = _auth_service(tmp_path)
    user, old_token = auth.register("owner", "safe-password")

    updated = auth.change_password(user.user_id, "new-safe-password")
    new_token = auth.create_token(updated)

    assert updated.username == "owner"
    assert auth.verify_token(old_token) is None
    assert auth.verify_token(new_token).user_id == user.user_id
    with pytest.raises(PermissionError, match="Invalid username or password"):
        auth.authenticate("owner", "safe-password")
    assert auth.authenticate("owner", "new-safe-password")[0].user_id == (
        user.user_id
    )


def test_workspace_profile_backfills_old_users_and_preserves_custom_values(
    tmp_path,
):
    auth = _auth_service(tmp_path)
    admin, _ = auth.register("owner", "safe-password")
    member = auth.create_user(username="member", password="safe-password")
    with sqlite3.connect(tmp_path / "control.db") as db:
        db.execute(
            "UPDATE hub_users SET profile_json = ? WHERE user_id = ?",
            (
                json.dumps({"schema_version": 1, "display_name": "Owner"}),
                admin.user_id,
            ),
        )
    auth.update_user(member.user_id, profile={"workspace_dir": "/data/member"})
    reopened = _auth_service(tmp_path)
    assert (
        reopened.get_user(admin.user_id).profile["workspace_dir"]
        == "/workspace"
    )
    assert reopened.get_user(admin.user_id).profile["display_name"] == "Owner"
    assert (
        reopened.get_user(member.user_id).profile["workspace_dir"]
        == "/data/member"
    )
    with sqlite3.connect(tmp_path / "control.db") as db:
        profile = json.loads(
            db.execute(
                "SELECT profile_json FROM hub_users WHERE user_id = ?",
                (admin.user_id,),
            ).fetchone()[0],
        )
    assert profile["workspace_dir"] == "/workspace"
    for invalid in (
        "/",
        "/usr/share",
        "/app/working",
        "/home/../usr",
        "relative",
    ):
        with pytest.raises(ValueError):
            auth.update_user(
                member.user_id,
                profile={"workspace_dir": invalid},
            )


def test_ad_logins_keep_one_workspace_and_update_directory_role(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("QWENPAW_HUB_AD_URL", "ldaps://dc.example.test")
    auth = _auth_service(tmp_path)
    guid = uuid4()
    upn = "member@example.test"
    with patch(
        "qwenpaw.hub.auth.ActiveDirectory.authenticate",
        return_value=DirectoryIdentity(guid, upn, True),
    ), ThreadPoolExecutor(max_workers=3) as executor:
        logins = list(
            executor.map(
                lambda _: auth.authenticate(upn, "password"),
                range(3),
            ),
        )

    user, token = logins[0]
    assert {item.user_id for item, _ in logins} == {user.user_id}
    assert auth.user_count() == 1
    assert user.is_admin
    assert user.auth_source == "ad"
    payload = auth.read_token_payload(token)
    assert payload["exp"] - payload["iat"] == 15 * 60
    assert auth.verify_token(token).is_admin
    # Tokens issued by the original pre-authorized AD implementation lack this claim.
    payload.pop("auth_source")
    assert auth.verify_token(auth.sign_token_payload(payload)) is None
    with sqlite3.connect(auth.database_path) as connection:
        assert connection.execute(
            "SELECT password_hash, password_salt FROM hub_users",
        ).fetchone() == ("", "")
        assert connection.execute(
            "SELECT tenant_id FROM hub_tenants WHERE tenant_type = 'personal'",
        ).fetchall() == [(f"personal-{user.user_id}",)]

    renamed = "renamed@example.test"
    with patch(
        "qwenpaw.hub.auth.ActiveDirectory.authenticate",
        return_value=DirectoryIdentity(guid, renamed, False),
    ):
        member, _ = auth.authenticate(renamed, "password")
    assert member.user_id == user.user_id
    assert member.username == renamed
    assert not member.is_admin
    assert auth.verify_token(token) is None


def test_ad_login_never_links_an_existing_local_username(
    tmp_path,
    monkeypatch,
):
    auth = _auth_service(tmp_path)
    user = auth.initialize_admin("member@example.test", "safe-password")
    token = auth.create_token(user)
    monkeypatch.setenv("QWENPAW_HUB_AD_URL", "ldaps://dc.example.test")
    assert auth.verify_token(token) is None
    with patch(
        "qwenpaw.hub.auth.ActiveDirectory.authenticate",
        return_value=DirectoryIdentity(uuid4(), user.username, False),
    ):
        member, member_token = auth.authenticate(user.username, "password")
    assert member.user_id != user.user_id
    assert not member.is_admin
    assert auth.verify_token(member_token) == member
    assert auth.get_user(user.user_id) == user

    monkeypatch.delenv("QWENPAW_HUB_AD_URL")
    local, _ = auth.authenticate(user.username, "safe-password")
    assert local.user_id == user.user_id
    assert auth.verify_token(member_token) is None


@pytest.mark.parametrize("disabled", [False, True])
def test_directory_recheck_revokes_old_role_or_disabled_account(
    tmp_path,
    monkeypatch,
    disabled,
):
    monkeypatch.setenv("QWENPAW_HUB_AD_READER_UPN", "reader@example.test")
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(
        "qwenpaw.hub.auth.time",
        SimpleNamespace(time=time.time, monotonic=lambda: clock.now),
    )
    auth = _auth_service(tmp_path)
    guid = uuid4()
    upn = "member@example.test"
    admin = DirectoryIdentity(guid, upn, True)
    member = DirectoryIdentity(guid, upn, False)
    with (
        patch(
            "qwenpaw.hub.auth.ActiveDirectory.authenticate",
            return_value=admin,
        ),
        patch(
            "qwenpaw.hub.auth.ActiveDirectory.lookup_identity",
            side_effect=[admin, admin, None if disabled else member, member],
        ) as lookup,
    ):
        user, token = auth.authenticate(upn, "password")
        assert auth.verify_token(token) == user
        assert lookup.call_count == 1
        clock.now += 31
        with ThreadPoolExecutor(max_workers=4) as executor:
            active_users = list(executor.map(auth.verify_token, [token] * 4))
        assert active_users == [user] * 4
        assert lookup.call_count == 2

        clock.now += 31
        assert auth.verify_token(token) is None
        changed = auth.get_user(user.user_id)
        assert changed.disabled == disabled
        assert changed.token_version == user.token_version + 1
        if not disabled:
            assert not changed.is_admin

        returned, new_token = auth.authenticate(upn, "password")
        assert returned.user_id == user.user_id
        assert returned.role == "user"
        assert auth.verify_token(new_token) == returned
        assert auth.verify_token(token) is None
        assert lookup.call_count == 4


def test_ad_reassigned_upn_keeps_workspaces_separate(tmp_path, monkeypatch):
    monkeypatch.setenv("QWENPAW_HUB_AD_URL", "ldaps://dc.example.test")
    auth = _auth_service(tmp_path)
    old_guid = uuid4()
    upn = "member@example.test"
    renamed = "former-member@example.test"
    with patch(
        "qwenpaw.hub.auth.ActiveDirectory.authenticate",
        side_effect=[
            DirectoryIdentity(old_guid, upn, False),
            DirectoryIdentity(uuid4(), upn.upper(), False),
            DirectoryIdentity(old_guid, renamed, False),
        ],
    ):
        old, old_token = auth.authenticate(upn, "password")
        current, current_token = auth.authenticate(upn, "password")
        assert current.user_id != old.user_id
        assert auth.verify_token(old_token) is None
        assert auth.get_user(old.user_id).disabled
        assert auth.list_users_page(page=1, page_size=10) == ([current], 1)
        restored, restored_token = auth.authenticate(renamed, "password")

    assert restored.user_id == old.user_id
    assert restored.username == renamed
    assert auth.verify_token(restored_token) == restored
    assert auth.verify_token(current_token) == current
    assert auth.verify_token(old_token) is None
    with sqlite3.connect(auth.database_path) as connection:
        tenants = connection.execute(
            "SELECT tenant_id FROM hub_tenants WHERE tenant_type = 'personal'",
        ).fetchall()
    assert set(tenants) == {
        (f"personal-{old.user_id}",),
        (f"personal-{current.user_id}",),
    }
