"""Validate archived questions against the current project and enterprise sources."""

import json
import time
from types import SimpleNamespace

import httpx
import pytest
from pydantic import ValidationError

from qwenpaw.enterprise_chat import (
    MANAGED_QUERY_CONTRACT,
    PROJECT_CONTRACT_HEADER,
    PROJECT_QUERY_CONTRACT,
    QUERY_CONTRACT_HEADER,
    QUERY_CONTRACT_PATH,
    QUERY_ID_HEADER,
    TOOL_PATH,
    TURN_HEADER,
)
from qwenpaw.hub.database import connect_hub_database
from qwenpaw.hub.enterprise import EnterpriseSettings
from qwenpaw.hub.maintenance import (
    MaintenanceError,
    backup_control,
    restore_control,
    verify_control,
)
from qwenpaw.hub.project_history import purge_expired_history
from tests.unit.hub.test_control_app import (
    _client,
    _create_user,
    _headers,
    _register,
)
from tests.unit.hub.test_enterprise_projects import (
    ADMIN,
    QUESTION,
    _project,
    _session,
    configuration as configuration,
)

REQUEST = {"agent_id": "buyer", "question": "Private sourcing question"}
ANSWER = {"answer": "Private purchasing report"}
RESOURCES = {
    "jira": ["OPS"],
    "knowledge": ["KB_PURCHASE"],
    "gitlab": ["101"],
    "oa": ["OA-7"],
}
TOOLS = {
    "jira": {"project": "OPS", "issue": "OPS-7"},
    "knowledge": {"question": "Private focused search"},
    "gitlab/project": {"project": "101"},
    "oa": {"order_id": "OA-7"},
}
TABLE = "hub_enterprise_project_history"


@pytest.fixture
def scenario(tmp_path, configuration):
    config, settings = configuration
    settings.update(
        project_history_enabled=True, project_history_retention_days=7
    )
    config.write_text(json.dumps(settings))
    flags = SimpleNamespace(
        reads=True, malformed=False, status=None, changed=False, revoke=False
    )
    reads = []
    grants = []
    database = tmp_path / "control.db"

    async def proxy(request):
        if request.url.path == f"/api/{QUERY_CONTRACT_PATH}":
            return httpx.Response(
                204,
                headers={
                    QUERY_CONTRACT_HEADER: MANAGED_QUERY_CONTRACT,
                    PROJECT_CONTRACT_HEADER: PROJECT_QUERY_CONTRACT,
                },
            )
        assert not request.url.query
        assert json.loads(await request.aread()) == REQUEST
        token = request.headers[TURN_HEADER]
        state = client.app.state
        claims = state.auth_service.read_token_payload(token)
        grants.append(claims)
        if claims.get("archive") is True and flags.reads:
            record = next(
                row
                for row in state.runtime_service.registry.list()
                if row.owner_user_id == owner.user_id
            )
            credential = state.model_catalog.issue_token(record)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=state.model_listener.app),
                base_url="http://listener.test",
                headers={**_headers(credential), TURN_HEADER: token},
            ) as listener:
                (
                    await listener.get(f"{TOOL_PATH}/project-context")
                ).raise_for_status()
                for operation, input in TOOLS.items():
                    response = await listener.post(
                        f"{TOOL_PATH}/{operation}", json=input
                    )
                    response.raise_for_status()
        if flags.malformed:
            return httpx.Response(200, json={"unexpected": ANSWER["answer"]})
        return httpx.Response(
            200,
            headers={"Content-Type": "application/json"},
            stream=httpx.ByteStream(json.dumps(ANSWER).encode()),
        )

    def upstream(request):
        if request.url.host == "akb.example.test":
            assert request.headers["X-QwenPaw-Identity"]
            if request.method == "GET":
                return httpx.Response(
                    200,
                    json={
                        "success": True,
                        "data": [
                            {
                                "knowledgeBaseId": "KB_PURCHASE",
                                "name": "Purchasing",
                            },
                            {
                                "knowledgeBaseId": "KB_OTHER",
                                "name": "Outside the project",
                            },
                        ],
                    },
                )
            assert (
                json.loads(request.content)["knowledgeBaseId"] == "KB_PURCHASE"
            )
            reads.append("knowledge")
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {"chunks": [{"content": "Supplier policy"}]},
                },
            )

        assert request.headers["Authorization"].startswith("Bearer ")
        rpc = json.loads(request.content)
        tool = rpc["params"]["name"]
        reads.append(tool)
        if tool == "get_jira_issue":
            result = {"issue_key": "OPS-7", "summary": "Purchase approved"}
        elif tool == "get_oa_work_order":
            if flags.status == 403:
                result = {"code": "ASSET_UNAVAILABLE"}
            elif flags.status is not None:
                return httpx.Response(flags.status)
            else:
                result = {
                    "asset_id": "OA-7",
                    "status": "DONE" if flags.changed else "PENDING",
                }
            if flags.revoke:
                with connect_hub_database(database) as db:
                    db.execute(
                        "DELETE FROM hub_enterprise_project_members WHERE project_id = ? AND owner_user_id = ?",
                        (project["id"], owner.user_id),
                    )
        else:
            assert rpc["params"]["arguments"]["asset_id"] == "101"
            result = {
                "asset_id": "101",
                "path": "test/buyer",
                "name": "Buyer",
                "default_branch": "main",
                "archived": False,
            }
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": rpc["id"],
                "result": {"structuredContent": result},
            },
        )

    with _client(
        tmp_path,
        httpx.MockTransport(proxy),
        enterprise_transport=httpx.MockTransport(upstream),
    ) as client:
        admin = _headers(_register(client, "owner"))
        owner, token = _create_user(client, "alice")
        other, other_token = _create_user(client, "bob")
        headers, other_headers = _headers(token), _headers(other_token)
        project, policy = _project(
            client, admin, owner, other, resources=RESOURCES
        )
        _, thread = _session(client, project, headers)
        _, other_thread = _session(client, project, other_headers)

        def query(*, archive=True, body=REQUEST):
            params = {
                "project_id": project["id"],
                "project_session_id": thread.rsplit("/", 1)[1],
            }
            if archive:
                params["archive"] = "true"
            return client.post(
                QUESTION, params=params, headers=headers, json=body
            )

        yield SimpleNamespace(
            client=client,
            owner=owner,
            headers=headers,
            other=other_headers,
            admin=admin,
            project=project,
            policy=policy,
            thread=thread,
            other_thread=other_thread,
            history=thread + "/history",
            query=query,
            flags=flags,
            reads=reads,
            grants=grants,
            database=database,
        )


def test_history_uses_current_sources_and_hides_revoked_data(scenario):
    s = scenario
    s.query(archive=False).raise_for_status()
    assert s.client.get(s.history, headers=s.headers).json() == {"items": []}
    assert "archive" not in s.grants[0]
    saved = s.query().raise_for_status()
    query_id = saved.headers[QUERY_ID_HEADER]
    assert (
        saved.json() == ANSWER and "no-store" in saved.headers["Cache-Control"]
    )
    assert s.grants[-1]["archive"] is True and REQUEST["question"] not in str(
        s.grants[-1]
    )
    original_reads = list(s.reads)
    assert len(original_reads) == 4
    index = s.client.get(s.history, headers=s.headers)
    assert "no-store" in index.headers["Cache-Control"]
    [item] = index.json()["items"]
    assert (
        item.keys() == {"id", "created_at", "expires_at"}
        and item["id"] == query_id
    )
    assert len(s.reads) == len(original_reads)

    entry = f"{s.history}/{query_id}"
    for headers in (s.admin, s.other):
        assert s.client.get(entry, headers=headers).status_code == 404
    assert (
        s.client.get(
            f"{s.other_thread}/history/{query_id}", headers=s.other
        ).status_code
        == 404
    )
    assert len(s.reads) == len(original_reads)
    assert s.client.get(entry, headers=s.headers).json() == {
        "question": REQUEST["question"],
        **ANSWER,
    }
    assert s.reads == original_reads * 2

    s.flags.changed = True
    stale = s.client.get(entry, headers=s.headers)
    assert stale.status_code == 409 and ANSWER["answer"] not in stale.text
    s.flags.changed = False
    for upstream, expected in [(403, 403), (503, 503)]:
        s.flags.status = upstream
        denied = s.client.get(entry, headers=s.headers)
        assert (
            denied.status_code == expected
            and ANSWER["answer"] not in denied.text
        )
    s.flags.status = None
    s.flags.revoke = True
    revoked = s.client.get(entry, headers=s.headers)
    assert revoked.status_code == 404 and ANSWER["answer"] not in revoked.text
    with connect_hub_database(s.database) as db:
        assert db.execute(f"SELECT COUNT(*) FROM {TABLE}").fetchone()[0] == 0
        events = db.execute(
            "SELECT detail_json FROM hub_audit_events WHERE action = 'enterprise.project.history.open'",
        ).fetchall()
        assert [json.loads(event[0]) for event in events] == [
            {"source_count": 4}
        ]


def test_history_fails_closed_and_can_be_deleted_after_note_edit(scenario):
    s = scenario
    s.flags.reads = False
    failed = s.query()
    assert failed.status_code == 409 and ANSWER["answer"] not in failed.text
    s.flags.reads = True
    s.flags.malformed = True
    invalid = s.query()
    assert invalid.status_code == 502 and ANSWER["answer"] not in invalid.text
    assert s.query(body={**REQUEST, "agent_id": "other"}).status_code == 403
    invalid_payload = {**REQUEST, "question": "unexpected body marker" * 3000}
    assert s.query(body=invalid_payload).status_code == 413
    with connect_hub_database(s.database) as db:
        assert db.execute(f"SELECT COUNT(*) FROM {TABLE}").fetchone()[0] == 0

    s.flags.malformed = False
    saved = s.query().raise_for_status()
    entry = f"{s.history}/{saved.headers[QUERY_ID_HEADER]}"
    s.client.put(
        s.thread + "/note",
        headers=s.headers,
        json={"text": "New note", "revision": 0},
    ).raise_for_status()
    before = len(s.reads)
    assert s.client.get(entry, headers=s.headers).status_code == 409
    assert len(s.reads) == before
    assert s.client.delete(entry, headers=s.other).status_code == 404
    assert s.client.delete(entry, headers=s.headers).status_code == 204
    assert s.client.get(s.history, headers=s.headers).json() == {"items": []}
    receipts = s.client.get(s.thread + "/receipts", headers=s.headers).json()[
        "items"
    ]
    assert any(
        item["query_id"] == saved.headers[QUERY_ID_HEADER] for item in receipts
    )


def test_history_snapshot_verifies_scope_and_restore_discards_answers(
    scenario, tmp_path
):
    s = scenario
    ids = [
        s.query().raise_for_status().headers[QUERY_ID_HEADER] for _ in range(2)
    ]
    with connect_hub_database(s.database) as db:
        rows = db.execute(
            f"SELECT query_id, encrypted_payload FROM {TABLE} ORDER BY sequence"
        ).fetchall()
        assert [row[0] for row in rows] == ids
        for row in rows:
            assert all(
                text.encode() not in row[1]
                for text in (
                    REQUEST["question"],
                    ANSWER["answer"],
                    "Private focused search",
                )
            )
    snapshot = tmp_path / "history-backup"
    backup_control(tmp_path, snapshot)
    verify_control(snapshot)
    restored = tmp_path / "recovered-history"
    restore_control(snapshot, restored)
    with connect_hub_database(restored / "control.db") as db:
        assert db.execute(f"SELECT COUNT(*) FROM {TABLE}").fetchone()[0] == 0

    with connect_hub_database(s.database) as db:
        db.execute(
            f"UPDATE {TABLE} SET encrypted_payload = ? WHERE query_id = ?",
            (rows[1][1], ids[0]),
        )
    assert (
        s.client.get(f"{s.history}/{ids[0]}", headers=s.headers).status_code
        == 503
    )
    with pytest.raises(MaintenanceError):
        backup_control(tmp_path, tmp_path / "bad-history-backup")


def test_history_capacity_expiry_and_policy_publication(scenario):
    s = scenario
    first = s.query().raise_for_status().headers[QUERY_ID_HEADER]
    with connect_hub_database(s.database) as db:
        row = db.execute(
            f"SELECT * FROM {TABLE} WHERE query_id = ?", (first,)
        ).fetchone()
        # Simulate a full session to exercise eviction without repeating live queries.
        for idx in range(19):
            db.execute(
                f"INSERT INTO {TABLE}(query_id,session_id,ready,encrypted_payload,created_at,expires_at) "
                "VALUES (?,?,1,?,?,?)",
                (
                    f"{idx:032x}",
                    row["session_id"],
                    row["encrypted_payload"],
                    row["created_at"],
                    row["expires_at"],
                ),
            )
    latest = s.query().raise_for_status().headers[QUERY_ID_HEADER]
    index = s.client.get(s.history, headers=s.headers).json()["items"]
    assert len(index) == 20 and index[0]["id"] == latest
    assert first not in {item["id"] for item in index}
    past = int(time.time()) - 2
    with connect_hub_database(s.database) as db:
        db.execute(
            f"UPDATE {TABLE} SET created_at = ?, expires_at = ? WHERE query_id = ?",
            (past - 10, past, latest),
        )
    assert (
        s.client.get(f"{s.history}/{latest}", headers=s.headers).status_code
        == 404
    )
    assert (
        len(s.client.get(s.history, headers=s.headers).json()["items"]) == 19
    )
    purge_expired_history(s.database, None)
    with connect_hub_database(s.database) as db:
        assert (
            db.execute(
                f"SELECT 1 FROM {TABLE} WHERE query_id = ?", (latest,)
            ).fetchone()
            is None
        )
    s.client.put(
        f"{ADMIN}/{s.project['id']}",
        headers=s.admin,
        json={**s.policy, "revision": 1, "resources": {"jira": ["OPS"]}},
    ).raise_for_status()
    with connect_hub_database(s.database) as db:
        assert db.execute(f"SELECT COUNT(*) FROM {TABLE}").fetchone()[0] == 0


def test_history_is_opt_in_and_invalid_configuration_is_rejected(
    tmp_path, configuration
):
    _, settings = configuration
    for fields in [
        {"project_workspaces_enabled": False, "project_history_enabled": True},
        {"project_history_enabled": "true"},
        {"project_history_retention_days": 0},
        {"project_history_retention_days": 91},
    ]:
        with pytest.raises(ValidationError):
            EnterpriseSettings.model_validate({**settings, **fields})
    with _client(tmp_path) as client:
        admin = _headers(_register(client, "owner"))
        owner, token = _create_user(client, "alice")
        headers = _headers(token)
        project, _ = _project(client, admin, owner)
        _, thread = _session(client, project, headers)
        assert (
            client.get(thread + "/history", headers=headers).status_code == 404
        )
        assert (
            client.post(
                QUESTION,
                headers=headers,
                params={"archive": "true"},
                json=REQUEST,
            ).status_code
            == 422
        )
        params = {
            "archive": "true",
            "project_id": project["id"],
            "project_session_id": thread.rsplit("/", 1)[1],
        }
        assert (
            client.post(
                QUESTION, headers=headers, params=params, json=REQUEST
            ).status_code
            == 404
        )
