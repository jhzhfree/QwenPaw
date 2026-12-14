"""Verify task group access, durable notifications, files and robot monitoring."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from cryptography.fernet import Fernet

from qwenpaw.hub.auth import HubAuthService
from qwenpaw.hub.credentials import TenantCredentialVault
from qwenpaw.hub.database import connect_hub_database
from qwenpaw.hub.delivery_groups import MAX_FILE_BYTES, DeliveryGroups
from qwenpaw.hub.delivery_store import DeliveryStore
from qwenpaw.hub.enterprise_projects import ProjectStore
from qwenpaw.hub.operations import HubOperationsStore
from tests.unit.hub.test_delivery_workbench import _assign, _change
from tests.unit.hub.test_delivery_workbench import collaboration as collaboration
from tests.unit.hub.test_enterprise_projects import configuration as configuration


def _create(client, base, headers):
    return (
        client.post(
            f"{base}/work",
            headers=headers,
            json={
                "kind": "coordination",
                "title": "Supplier release",
                "brief": "Coordinate validation",
            },
        )
        .raise_for_status()
        .json()
    )


def _unread(client, base, work, headers):
    items = (
        client.get(f"{base}/work", headers=headers).raise_for_status().json()["items"]
    )
    return next(item["unread_mentions"] for item in items if item["work_id"] == work)


def test_task_chat_preserves_stage_version_and_targets_mentions(collaboration):
    client, _, users, h, _, _, _, base, update_team, roles = collaboration
    work = _create(client, base, h["lead"])
    key = work["work_id"]
    url = f"{base}/work/{key}"
    work = _assign(
        client, base, work, "coordinate_engineering", h["lead"], users["engineer"]
    )
    cursor = (
        client.get(f"{url}/events", headers=h["qa"])
        .raise_for_status()
        .json()["items"][0]["revision"]
    )
    body = {
        "kind": "discussion",
        "text": "Can we test today?",
        "mentions": [users["engineer"].user_id],
        "request_id": uuid4().hex,
    }
    for _ in range(2):
        assert (
            client.post(f"{url}/messages", headers=h["qa"], json=body).status_code
            == 204
        )
    assert (
        client.post(
            f"{url}/messages",
            headers=h["qa"],
            json={**body, "text": "A changed message"},
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"{url}/messages",
            headers=h["qa"],
            json={
                "kind": "discussion",
                "text": "Cross-project mention",
                "mentions": [users["outsider"].user_id],
            },
        ).status_code
        == 422
    )
    page = (
        client.get(f"{url}/events", params={"after": cursor}, headers=h["engineer"])
        .raise_for_status()
        .json()
    )
    assert not page["more_after"]
    assert len(page["items"]) == 1
    message = page["items"][0]
    assert message["detail"]["mentions"] == [
        {"user_id": users["engineer"].user_id, "username": "engineer"}
    ]
    assert _unread(client, base, key, h["engineer"]) == 1
    assert _unread(client, base, key, h["lead"]) == 0
    client.put(
        f"{url}/group/read",
        json={"through": message["revision"]},
        headers=h["engineer"],
    ).raise_for_status()
    client.put(
        f"{url}/group/read", json={"through": cursor}, headers=h["engineer"]
    ).raise_for_status()
    assert _unread(client, base, key, h["engineer"]) == 0
    assert client.get(f"{url}/events", headers=h["outsider"]).status_code == 404

    # A colleague's message cannot make a valid stage form stale.
    started = _change(
        client, base, work, "coordinate_engineering", "start", h["engineer"]
    )
    assert started["revision"] == work["revision"] + 1
    event = (
        client.get(f"{url}/events", headers=h["engineer"])
        .raise_for_status()
        .json()["items"][0]
    )
    assert event["revision"] > message["revision"]

    update_team({**roles, "engineer": []}).raise_for_status()
    assert client.get(f"{url}/events", headers=h["engineer"]).status_code == 403
    assert (
        client.post(f"{url}/messages", headers=h["engineer"], json=body).status_code
        == 403
    )


def test_bot_reports_and_employee_files_stay_in_the_task_group(collaboration):
    client, _, _, h, _, _, _, base, _, _ = collaboration
    work = _create(client, base, h["lead"])
    url = f"{base}/work/{work['work_id']}"
    body = {"kind": "discussion", "text": "@任务机器人 报告", "request_id": uuid4().hex}
    for _ in range(2):
        client.post(
            f"{url}/messages", headers=h["product"], json=body
        ).raise_for_status()
    page = client.get(f"{url}/events", headers=h["qa"]).raise_for_status().json()
    bot, question, published = page["items"]
    assert published["kind"] == "created"
    assert bot["kind"] == "bot"
    assert bot["reply_to"] == question["revision"]
    assert bot["detail"]["command"] == "report"
    assert bot["detail"]["total"] == 4
    link = f"{url}/group/files/{bot['revision']}"
    report = client.get(link, headers=h["qa"]).raise_for_status()
    assert report.json()["work_id"] == work["work_id"]
    assert len(report.json()["stages"]) == 4
    assert report.headers["Cache-Control"] == "private, no-store"
    assert report.headers["Content-Disposition"].startswith("attachment;")
    assert report.headers["X-Content-Type-Options"] == "nosniff"
    assert client.get(link, headers=h["outsider"]).status_code == 404
    assert (
        client.post(
            f"{url}/messages", headers=h["qa"], json={"kind": "bot", "text": "Spoofed"}
        ).status_code
        == 422
    )

    params = {"filename": "执行记录.txt", "request_id": uuid4().hex}
    data = "基线验证通过".encode()
    for _ in range(2):
        client.post(
            f"{url}/group/files", headers=h["qa"], params=params, content=data
        ).raise_for_status()
    latest = (
        client.get(f"{url}/events", headers=h["product"])
        .raise_for_status()
        .json()["items"]
    )
    attachment = latest[0]
    assert len(latest) == 4
    assert attachment["attachment"] == {"name": "执行记录.txt", "size": len(data)}
    employee_file = client.get(
        f"{url}/group/files/{attachment['revision']}", headers=h["lead"]
    ).raise_for_status()
    assert employee_file.content == data
    other = _create(client, base, h["lead"])["work_id"]
    assert (
        client.get(
            f"{base}/work/{other}/group/files/{attachment['revision']}",
            headers=h["lead"],
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"{url}/group/files", headers=h["qa"], params=params, content=b"changed"
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"{url}/group/files",
            headers=h["qa"],
            params={"filename": "../report"},
            content=data,
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"{url}/group/files",
            headers=h["qa"],
            params={"filename": "large"},
            content=b"0" * (MAX_FILE_BYTES + 1),
        ).status_code
        == 413
    )


def test_group_cursors_cover_the_backlog_without_duplicates(collaboration):
    client, _, _, h, _, _, _, base, _, _ = collaboration
    work = _create(client, base, h["lead"])
    url = f"{base}/work/{work['work_id']}"
    for index in range(42):
        client.post(
            f"{url}/messages",
            headers=h["lead"],
            json={"kind": "discussion", "text": f"Discussion {index}"},
        ).raise_for_status()
    first = (
        client.get(f"{url}/events", headers=h["qa"], params={"after": 1})
        .raise_for_status()
        .json()
    )
    assert first["more_after"]
    assert [item["revision"] for item in first["items"]] == list(range(2, 42))
    second = (
        client.get(f"{url}/events", headers=h["qa"], params={"after": 41})
        .raise_for_status()
        .json()
    )
    assert not second["more_after"]
    assert [item["revision"] for item in second["items"]] == [42, 43]
    latest = client.get(f"{url}/events", headers=h["qa"]).raise_for_status().json()
    assert latest["next_before"] == 4
    oldest = (
        client.get(f"{url}/events", headers=h["qa"], params={"before": 4})
        .raise_for_status()
        .json()
    )
    assert [item["revision"] for item in oldest["items"]] == [3, 2, 1]


def test_monitor_notifies_once_per_blocked_stage(tmp_path, collaboration):
    client, _, users, h, project, _, _, base, _, _ = collaboration
    work = _create(client, base, h["lead"])
    url = f"{base}/work/{work['work_id']}"
    stage = "coordinate_engineering"
    work = _assign(client, base, work, stage, h["lead"], users["engineer"])
    work = _change(client, base, work, stage, "start", h["engineer"])
    blocked = _change(
        client,
        base,
        work,
        stage,
        "block",
        h["engineer"],
        result={"summary": "Waiting for staging"},
    )

    database = tmp_path / "control.db"
    with connect_hub_database(database) as db:
        scope = db.execute(
            "SELECT connection_scope FROM hub_enterprise_projects WHERE project_id = ?",
            (project["id"],),
        ).fetchone()[0]
    operations = HubOperationsStore(database, tmp_path)
    projects = ProjectStore(operations, scope, Fernet(Fernet.generate_key()))
    auth = HubAuthService(
        database, TenantCredentialVault(database, tmp_path / "secrets" / ".vault_key")
    )
    groups = DeliveryGroups(DeliveryStore(projects, auth))
    groups.remind_blocked(24)
    assert _unread(client, base, work["work_id"], h["engineer"]) == 0
    with connect_hub_database(database) as db:
        db.execute(
            "UPDATE hub_delivery_events SET created_at = ? WHERE work_id = ? AND kind = 'block'",
            (
                (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat(),
                work["work_id"],
            ),
        )
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(groups.remind_blocked, [24, 24]))
    events = (
        client.get(f"{url}/events", headers=h["engineer"])
        .raise_for_status()
        .json()["items"]
    )
    reminders = [event for event in events if event["kind"] == "bot_reminder"]
    assert len(reminders) == 1
    assert reminders[0]["stage_key"] == stage
    assert reminders[0]["detail"]["mentions"][0]["user_id"] == users["engineer"].user_id
    assert _unread(client, base, work["work_id"], h["engineer"]) == 1
    _change(client, base, blocked, stage, "start", h["engineer"])
