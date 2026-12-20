"""Project workspace acceptance through the Hub and private tool listener."""

import json
import sqlite3
from functools import partial
from types import SimpleNamespace

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient

from qwenpaw.app.routers import enterprise_query
from qwenpaw.enterprise_chat import (
    MANAGED_QUERY_CONTRACT,
    PROJECT_CONTRACT_HEADER,
    PROJECT_QUERY_CONTRACT,
    QUERY_CONTRACT_HEADER,
    QUERY_CONTRACT_PATH,
    QUERY_ID_HEADER,
    QUERY_PATH,
    TOOL_PATH,
    TURN_HEADER,
)
from qwenpaw.hub.credentials import TenantCredentialVault
from qwenpaw.hub.database import connect_hub_database
from qwenpaw.hub.maintenance import (
    MaintenanceError,
    backup_control,
    restore_control,
    verify_control,
)
from qwenpaw.hub.model_service.api_models import ConnectionBody, ModelBody
from qwenpaw.hub.model_service.catalog import ModelCatalog
from qwenpaw.hub.model_service.storage import GovernanceStore
from qwenpaw.hub.operations import HubOperationsStore
from qwenpaw.runtime import enterprise_tools
from qwenpaw.runtime.builder import AgentBuilder
from tests.unit.app.test_enterprise_chat_tools import QueryModel
from tests.unit.hub.test_control_app import (
    _client,
    _create_user,
    _headers,
    _ProxyStream,
    _register,
)

ADMIN = "/api/hub/admin/enterprise/projects"
EMPLOYEE = "/api/hub/enterprise/projects"
QUESTION = f"/api/{QUERY_PATH}"


@pytest.fixture
def configuration(tmp_path, monkeypatch):
    database = tmp_path / "control.db"
    catalog = ModelCatalog(
        GovernanceStore(database),
        TenantCredentialVault(database, tmp_path / "secrets" / ".vault_key"),
    )
    connection = catalog.save_connection(
        ConnectionBody(
            name="Organization",
            base_url="https://model.example.test",
            api_key="fixture",
            quota_scope="enterprise",
        )
    )
    model = catalog.save_model(
        ModelBody(
            connection_id=connection["id"],
            name="Project model",
            upstream_model="fixture",
            supports_tool_calling=True,
        )
    )
    key = tmp_path / "enterprise.pem"
    key.write_bytes(
        rsa.generate_private_key(
            public_exponent=65537,
            key_size=2048,
        ).private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    status_secret = tmp_path / "status"
    status_secret.write_text("p" * 64)
    akb_key = tmp_path / "akb"
    akb_key.write_text("test-akb")
    config = tmp_path / "enterprise.json"
    settings = {
        "issuer": "https://hub.example.test/identity",
        "instance": "workspace-test",
        "signing_key_file": str(key),
        "workload_status_secret_file": str(status_secret),
        "knowledge": {
            "origin": "https://akb.example.test",
            "audience": "akb",
            "api_key_file": str(akb_key),
        },
        "jira_endpoint": "https://gateway.example.test/mcp/acme/jira/modern",
        "oa_endpoint": "https://gateway.example.test/mcp/acme/oa/modern",
        "gitlab_endpoint": "https://gateway.example.test/mcp/acme/gitlab/modern",
        "chat_tools_enabled": True,
        "chat_model_id": model["id"],
        "project_workspaces_enabled": True,
    }
    config.write_text(json.dumps(settings))
    monkeypatch.setenv("QWENPAW_HUB_ENTERPRISE_CONFIG_FILE", str(config))
    return config, settings


def _project(client, admin, *members, name="Procurement", resources=None):
    input = {
        "name": name,
        "revision": 0,
        "member_ids": [member.user_id for member in members],
        "resources": resources
        or {"knowledge": ["KB_PURCHASE"], "jira": ["OPS"]},
    }
    result = client.post(ADMIN, headers=admin, json=input)
    assert result.status_code == 201, result.text
    return result.json(), input


def _session(client, project, employee, agent="buyer", *, skill=None):
    base = f"{EMPLOYEE}/{project['id']}/sessions"
    result = client.post(
        base,
        headers=employee,
        json={
            "agent_id": agent,
            "title": f"{agent} session",
            **({"skill": skill} if skill is not None else {}),
        },
    )
    assert result.status_code == 201, result.text
    return base, f"{base}/{result.json()['id']}"


def test_project_access_epochs_and_note_recovery(
    tmp_path, configuration, monkeypatch
):
    db_root = tmp_path
    with _client(db_root) as client:
        admin = _headers(_register(client, "owner"))
        alice, token = _create_user(client, "alice")
        bob, other = _create_user(client, "bob")
        employee, colleague = _headers(token), _headers(other)
        assert client.get(EMPLOYEE).status_code == 401
        assert client.get(ADMIN, headers=employee).status_code == 403
        project, input = _project(client, admin, alice, bob)
        alternate, _ = _project(client, admin, alice, name="Engineering")
        with monkeypatch.context() as failing_audit:

            def fail(*_args, **_kwargs):
                raise sqlite3.OperationalError("test audit write failure")

            failing_audit.setattr(HubOperationsStore, "record", fail)
            with pytest.raises(sqlite3.OperationalError):
                client.put(
                    f"{ADMIN}/{project['id']}",
                    headers=admin,
                    json={**input, "revision": 1, "active": False},
                )
        assert len(client.get(EMPLOYEE, headers=employee).json()["items"]) == 2
        assert (
            "member_ids"
            not in client.get(EMPLOYEE, headers=employee).json()["items"][0]
        )
        assert [
            row["id"]
            for row in client.get(EMPLOYEE, headers=colleague).json()["items"]
        ] == [project["id"]]
        assert client.get(EMPLOYEE, headers=admin).json() == {"items": []}

        base, first = _session(client, project, employee)
        _, second = _session(client, project, employee)
        _, other_agent = _session(client, project, employee, "other")
        _, other_project = _session(client, alternate, employee)
        _, bob_session = _session(client, project, colleague)
        note = {"text": "Private purchasing note", "revision": 0}
        assert client.put(
            f"{first}/note", headers=employee, json=note
        ).json() == {**note, "revision": 1}
        assert (
            client.get(f"{second}/note", headers=employee).json()["text"]
            == note["text"]
        )
        for path, headers in (
            (other_agent, employee),
            (other_project, employee),
            (bob_session, colleague),
        ):
            assert client.get(f"{path}/note", headers=headers).json() == {
                "text": "",
                "revision": 0,
            }
        for headers in (colleague, admin):
            assert (
                client.get(f"{first}/note", headers=headers).status_code == 404
            )
        assert (
            client.put(
                f"{first}/note", headers=employee, json=note
            ).status_code
            == 409
        )

        # Removing somebody else and editing the display name leave Alice's grant intact.
        changed = {
            **input,
            "revision": 1,
            "name": "Purchasing",
            "member_ids": [alice.user_id],
        }
        assert (
            client.put(
                f"{ADMIN}/{project['id']}", headers=admin, json=changed
            ).json()["revision"]
            == 2
        )
        assert (
            client.get(f"{first}/note", headers=employee).json()["text"]
            == note["text"]
        )
        assert (
            client.get(f"{bob_session}/note", headers=colleague).status_code
            == 404
        )
        assert (
            client.put(
                f"{ADMIN}/{project['id']}", headers=admin, json=changed
            ).status_code
            == 409
        )

        reduced = {**changed, "revision": 2, "resources": {"jira": ["FIN"]}}
        assert (
            client.put(
                f"{ADMIN}/{project['id']}", headers=admin, json=reduced
            ).status_code
            == 200
        )
        assert client.get(base, headers=employee).json() == {"items": []}
        assert client.get(f"{first}/note", headers=employee).status_code == 404
        restored_policy = {**input, "revision": 3}
        assert (
            client.put(
                f"{ADMIN}/{project['id']}", headers=admin, json=restored_policy
            ).status_code
            == 200
        )
        assert client.get(f"{first}/note", headers=employee).status_code == 404
        assert (
            client.get(f"{bob_session}/note", headers=colleague).status_code
            == 404
        )
        _, fresh = _session(client, project, employee)
        assert client.get(f"{fresh}/note", headers=employee).json() == {
            "text": "",
            "revision": 0,
        }
        client.put(
            f"{fresh}/note", headers=employee, json=note
        ).raise_for_status()

    with connect_hub_database(db_root / "control.db") as database:
        assert all(
            note["text"].encode() not in row[0]
            for row in database.execute(
                "SELECT encrypted_note FROM hub_enterprise_project_notes",
            )
        )
    snapshot, recovered = tmp_path / "snapshot", tmp_path / "recovered"
    backup_control(db_root, snapshot)
    verify_control(snapshot)
    restore_control(snapshot, recovered)
    with _client(recovered) as client:
        assert client.get(EMPLOYEE, headers=employee).status_code == 401
        token = client.post(
            "/api/auth/login",
            json={"username": "alice", "password": "safe-password"},
        ).json()["token"]
        assert client.get(EMPLOYEE, headers=_headers(token)).json() == {
            "items": []
        }
        admin_token = client.post(
            "/api/auth/login",
            json={"username": "owner", "password": "safe-password"},
        ).json()["token"]
        projects = client.get(ADMIN, headers=_headers(admin_token)).json()[
            "items"
        ]
        assert all(not project["active"] for project in projects)
    with connect_hub_database(db_root / "control.db") as database:
        database.execute(
            "UPDATE hub_enterprise_project_notes SET encrypted_note = ?",
            (b"invalid",),
        )
    with pytest.raises(MaintenanceError):
        backup_control(db_root, tmp_path / "invalid")
    assert not (tmp_path / "invalid").exists()


@pytest.mark.parametrize("fixed_base", (None, "KB_PURCHASE"))
def test_project_query_intersects_service_authority_and_rechecks_before_delivery(
    tmp_path, configuration, fixed_base
):
    config, settings = configuration
    settings["knowledge"]["fixed_base"] = fixed_base
    config.write_text(json.dumps(settings))
    forwarded = []
    connector_reads = []
    modern_runtime = False
    revoke_before_answer = False
    revoke_after_knowledge = False
    project_id, owner_id = "", ""

    def revoke():
        with connect_hub_database(tmp_path / "control.db") as db:
            db.execute(
                "DELETE FROM hub_enterprise_project_members WHERE project_id = ? AND owner_user_id = ?",
                (project_id, owner_id),
            )

    async def runtime(request):
        if request.url.path == f"/api/{QUERY_CONTRACT_PATH}":
            assert request.headers["X-QwenPaw-Runtime-Token"]
            assert (
                request.method == "GET" and TURN_HEADER not in request.headers
            )
            headers = {QUERY_CONTRACT_HEADER: MANAGED_QUERY_CONTRACT}
            if modern_runtime:
                headers[PROJECT_CONTRACT_HEADER] = PROJECT_QUERY_CONTRACT
            return httpx.Response(204, headers=headers)
        assert request.url.query == b""
        await request.aread()
        forwarded.append(request.headers[TURN_HEADER])
        if revoke_before_answer:
            revoke()
        return httpx.Response(200, stream=_ProxyStream())

    def upstream(request):
        if request.url.host == "akb.example.test":
            if request.method == "GET":
                return httpx.Response(
                    200,
                    json={
                        "success": True,
                        "data": [
                            {
                                "knowledgeBaseId": "KB_PURCHASE",
                                "name": "Procurement",
                            },
                            {
                                "knowledgeBaseId": "KB_OTHER",
                                "name": "Restricted outside project",
                            },
                        ],
                    },
                )
            base = json.loads(request.content)["knowledgeBaseId"]
            connector_reads.append(base)
            if revoke_after_knowledge:
                revoke()
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {"chunks": [{"content": "approved"}]},
                },
            )
        call = json.loads(request.content)
        if call["method"] == "tools/list":
            connector_reads.append("jira projects")
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": call["id"],
                    "result": {
                        "tools": [
                            {
                                "name": "search_jira_issues",
                                "_meta": {
                                    "io.enterprisemcp/jiraProjectGrants": [
                                        "FIN",
                                        "OPS",
                                    ],
                                },
                            },
                        ],
                    },
                },
            )
        connector_reads.append(call["params"]["name"])
        result = {"issue_key": "OPS-7", "summary": "project ticket"}
        if call["params"]["name"] == "search_jira_issues":
            assert call["params"]["arguments"] == {
                "asset_id": "OPS",
                "updated_within_days": 7,
                "start_at": 0,
            }
            result = {
                "asset_id": "OPS",
                "start_at": 0,
                "has_more": False,
                "issues": [
                    {
                        "issue_key": "OPS-7",
                        "summary": "project ticket",
                        "status": "Open",
                        "issue_type": "Task",
                    },
                ],
            }
        if "/gitlab/" in request.url.path:
            result = {
                "asset_id": "101",
                "path": "shop/supplier",
                "name": "Supplier",
                "default_branch": "main",
                "archived": False,
            }
        if "/oa/" in request.url.path:
            result = {"asset_id": "OA-1", "status": "PENDING"}
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": call["id"],
                "result": {"structuredContent": result},
            },
        )

    with _client(
        tmp_path,
        httpx.MockTransport(runtime),
        enterprise_transport=httpx.MockTransport(upstream),
    ) as client:
        admin = _headers(_register(client, "owner"))
        user, token = _create_user(client, "alice")
        headers = _headers(token)
        project, input = _project(
            client,
            admin,
            user,
            resources={
                "knowledge": ["KB_PURCHASE", "KB_HIDDEN"],
                "jira": ["OPS"],
                "oa": ["OA-1"],
                "gitlab": ["101"],
            },
        )
        project_id, owner_id = project["id"], user.user_id
        _, thread = _session(client, project, headers)
        client.put(
            thread + "/note",
            headers=headers,
            json={"revision": 0, "text": "scope note"},
        ).raise_for_status()
        query = {
            "project_id": project_id,
            "project_session_id": thread.rsplit("/", 1)[1],
        }
        body = {
            "agent_id": "buyer",
            "question": "Show only the current purchase policy",
        }
        assert (
            client.post(
                QUESTION,
                params={"project_id": project_id},
                headers=headers,
                json=body,
            ).status_code
            == 422
        )
        assert (
            client.post(
                QUESTION, params=query, headers=headers, json=body
            ).status_code
            == 503
        )
        assert not forwarded
        modern_runtime = True
        answer = client.post(
            QUESTION, params=query, headers=headers, json=body
        )
        assert answer.status_code == 200
        query_id = answer.headers[QUERY_ID_HEADER]
        assert answer.headers["Cache-Control"] == "private, no-store"
        receipts = client.get(thread + "/receipts", headers=headers).json()[
            "items"
        ]
        assert (
            receipts[0]["query_id"] == query_id
            and receipts[0]["status"] == 200
        )
        assert "question" not in receipts[0] and "answer" not in receipts[0]
        assert (
            client.get(
                f"/api/hub/enterprise/me/queries/{query_id}", headers=headers
            ).status_code
            == 404
        )
        state = client.app.state
        vault_token = state.model_catalog.issue_token(
            state.runtime_service.registry.list()[0]
        )
        runtime_headers = {**_headers(vault_token), TURN_HEADER: forwarded[0]}
        claims = state.auth_service.read_token_payload(forwarded[0])
        assert set(claims["services"]) == {"knowledge", "jira", "gitlab", "oa"}
        assert claims["project"]["agent"] == "buyer"
        assert "scope note" not in str(claims)
        with TestClient(state.model_listener.app) as listener:
            note = listener.get(
                f"{TOOL_PATH}/project-context", headers=runtime_headers
            )
            assert (
                note.json() == {"note": "scope note"}
                and "no-store" in note.headers["Cache-Control"]
            )
            assert (
                listener.post(
                    f"{TOOL_PATH}/jira",
                    headers=runtime_headers,
                    json={"project": "FIN", "issue": "FIN-1"},
                ).status_code
                == 403
            )
            assert (
                listener.post(
                    f"{TOOL_PATH}/jira/search",
                    headers=runtime_headers,
                    json={"project": "FIN"},
                ).status_code
                == 403
            )
            assert (
                listener.post(
                    f"{TOOL_PATH}/oa",
                    headers=runtime_headers,
                    json={"order_id": "OA-2"},
                ).status_code
                == 403
            )
            assert (
                listener.post(
                    f"{TOOL_PATH}/gitlab/project",
                    headers=runtime_headers,
                    json={"project": "102"},
                ).status_code
                == 403
            )
            assert (
                listener.post(
                    f"{TOOL_PATH}/knowledge",
                    headers=runtime_headers,
                    json={
                        "question": "Restricted outside project",
                        "base": "KB_OTHER",
                    },
                ).status_code
                == 403
            )
            assert connector_reads == []
            assert (
                listener.post(
                    f"{TOOL_PATH}/knowledge",
                    headers=runtime_headers,
                    json={"question": "Private catalog", "base": "KB_HIDDEN"},
                ).status_code
                == 403
            )
            assert connector_reads == []
            assert (
                listener.post(
                    f"{TOOL_PATH}/knowledge",
                    headers=runtime_headers,
                    json={"question": "Restricted outside project"},
                ).status_code
                == 200
            )
            assert connector_reads == ["KB_PURCHASE"]
            assert listener.post(
                f"{TOOL_PATH}/jira/projects",
                headers=runtime_headers,
                json={},
            ).raise_for_status().json() == {"projects": ["OPS"]}
            assert (
                listener.post(
                    f"{TOOL_PATH}/jira/search",
                    headers=runtime_headers,
                    json={"project": "OPS", "updated_within_days": 7},
                )
                .raise_for_status()
                .json()["issues"][0]["issue_key"]
                == "OPS-7"
            )
            assert (
                listener.post(
                    f"{TOOL_PATH}/jira",
                    headers=runtime_headers,
                    json={"project": "OPS", "issue": "OPS-7"},
                ).json()["summary"]
                == "project ticket"
            )
            assert (
                listener.post(
                    f"{TOOL_PATH}/gitlab/project",
                    headers=runtime_headers,
                    json={"project": "101"},
                ).json()["name"]
                == "Supplier"
            )
            assert (
                listener.post(
                    f"{TOOL_PATH}/oa",
                    headers=runtime_headers,
                    json={"order_id": "OA-1"},
                ).json()["status"]
                == "PENDING"
            )

            revoke_after_knowledge = True
            interrupted = listener.post(
                f"{TOOL_PATH}/knowledge",
                headers=runtime_headers,
                json={"question": "Project data"},
            )
            assert (
                interrupted.status_code == 404
                and "approved" not in interrupted.text
            )
            assert (
                listener.get(
                    f"{TOOL_PATH}/project-context", headers=runtime_headers
                ).status_code
                == 404
            )

            client.put(
                f"{ADMIN}/{project_id}",
                headers=admin,
                json={**input, "revision": 1},
            ).raise_for_status()
            _, next_thread = _session(client, project, headers)
            revoke_before_answer = True
            denied = client.post(
                QUESTION,
                params={
                    **query,
                    "project_session_id": next_thread.rsplit("/", 1)[1],
                },
                headers=headers,
                json=body,
            )
            assert denied.status_code == 404 and "QwenPaw" not in denied.text
            assert (
                client.get(
                    next_thread + "/receipts", headers=headers
                ).status_code
                == 404
            )
            if fixed_base is not None:
                revoke_before_answer = False
                incompatible, _ = _project(
                    client,
                    admin,
                    user,
                    resources={"knowledge": ["KB_OTHER"]},
                )
                _, thread = _session(client, incompatible, headers)
                client.post(
                    QUESTION,
                    headers=headers,
                    json=body,
                    params={
                        "project_id": incompatible["id"],
                        "project_session_id": thread.rsplit("/", 1)[1],
                    },
                ).raise_for_status()
                fixed_headers = {**runtime_headers, TURN_HEADER: forwarded[-1]}
                before = list(connector_reads)
                assert (
                    listener.post(
                        f"{TOOL_PATH}/knowledge",
                        headers=fixed_headers,
                        json={"question": "Incompatible fixed base"},
                    ).status_code
                    == 403
                )
                assert connector_reads == before


@pytest.mark.parametrize(
    "archive,skilled",
    ((False, False), (True, False), (False, True), (True, True)),
)
def test_project_query_runs_personal_agent_through_current_gateway(
    tmp_path,
    configuration,
    monkeypatch,
    archive,
    skilled,
):
    config, settings = configuration
    settings["project_history_enabled"] = archive
    settings["project_skills_enabled"] = skilled
    config.write_text(json.dumps(settings))
    runtime = FastAPI()
    runtime.include_router(enterprise_query.router, prefix="/api")
    model = QueryModel(detail_only=skilled)
    requests = []

    def build_model(_builder, profile, slot):
        assert profile.id == "buyer" and not profile.fallback_policy.enabled
        assert (
            slot.provider_id == "hub-managed"
            and slot.model == settings["chat_model_id"]
        )
        return model, None

    monkeypatch.setattr(AgentBuilder, "build_model", build_model)
    monkeypatch.setattr(
        enterprise_query,
        "load_config",
        lambda: SimpleNamespace(
            agents=SimpleNamespace(
                profiles={"buyer": SimpleNamespace(enabled=True)}
            ),
        ),
    )
    monkeypatch.setattr(
        enterprise_query,
        "load_agent_config",
        lambda agent: SimpleNamespace(
            id=agent,
            backend="qwenpaw",
            template_id=None,
            fallback_policy=SimpleNamespace(enabled=True),
        ),
    )

    def jira(request):
        body = json.loads(request.content)
        requests.append(body["params"]["arguments"])
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": body["id"],
                "result": {
                    "structuredContent": {
                        "issue_key": "OPS-7",
                        "summary": "Authorized fixture ticket",
                    }
                },
            },
        )

    with _client(
        tmp_path,
        httpx.ASGITransport(app=runtime),
        enterprise_transport=httpx.MockTransport(jira),
    ) as hub:
        state = hub.app.state
        admin = _headers(_register(hub, "owner"))
        employee, token = _create_user(hub, "alice")
        headers = _headers(token)
        hub.post(
            "/api/hub/me/runtime/restart", headers=headers
        ).raise_for_status()
        record = next(
            row
            for row in state.runtime_service.registry.list()
            if row.owner_user_id == employee.user_id
        )
        credentials = state.runtime_service.credential_provider(record)
        for key in (
            "QWENPAW_RUNTIME_INTERNAL_TOKEN",
            "QWENPAW_HUB_MODEL_TOKEN",
        ):
            monkeypatch.setenv(key, credentials[key])
        monkeypatch.setenv("QWENPAW_HUB_MODEL_URL", "http://hub-listener.test")
        monkeypatch.setattr(
            enterprise_tools,
            "httpx",
            SimpleNamespace(
                AsyncClient=partial(
                    httpx.AsyncClient,
                    transport=httpx.ASGITransport(
                        app=state.model_listener.app
                    ),
                ),
                Timeout=httpx.Timeout,
                HTTPError=httpx.HTTPError,
            ),
        )
        resources = {
            "jira": ["OPS"],
            **({"gitlab": ["101"]} if skilled else {}),
        }
        project, policy = _project(hub, admin, employee, resources=resources)
        instructions = (
            "Summarize the procurement ticket using the approved issue fields"
        )
        selected = None
        if skilled:
            catalog = "/api/hub/admin/enterprise/project-skills"
            draft = (
                hub.post(
                    catalog,
                    headers=admin,
                    json={
                        "revision": 0,
                        "definition": {
                            "name": "Buyer",
                            "description": "Procurement",
                            "instructions": instructions,
                            "operations": ["jira"],
                        },
                    },
                )
                .raise_for_status()
                .json()
            )
            skill_url = f"{catalog}/{draft['id']}"
            published = (
                hub.post(
                    skill_url + "/publish",
                    headers=admin,
                    json={"revision": draft["revision"]},
                )
                .raise_for_status()
                .json()
            )
            granted = (
                hub.put(
                    f"{skill_url}/projects/{project['id']}",
                    headers=admin,
                    json={
                        "mode": "fixed",
                        "version": 1,
                        "revision": published["revision"],
                    },
                )
                .raise_for_status()
                .json()
            )
            selected = {"id": draft["id"], "version": 1}
        _, thread = _session(hub, project, headers, skill=selected)
        hub.put(
            thread + "/note",
            headers=headers,
            json={
                "text": "Use this purchasing context",
                "revision": 0,
            },
        ).raise_for_status()
        params = {
            "project_id": project["id"],
            "project_session_id": thread.rsplit("/", 1)[1],
        }
        if archive:
            params["archive"] = "true"
        question = {"agent_id": "buyer", "question": "Read OPS-7"}
        answer = hub.post(
            QUESTION, headers=headers, json=question, params=params
        )
        assert answer.status_code == 200, answer.text
        assert answer.json() == {"answer": "Authorized fixture ticket"}
        assert "Use this purchasing context" in model.initial_inputs[0]
        assert (instructions in model.system_inputs[0]) == skilled
        assert len(requests) == 1
        if archive:
            archived = hub.get(
                thread + "/history/" + answer.headers[QUERY_ID_HEADER],
                headers=headers,
            )
            assert archived.status_code == 200, archived.text
            assert archived.json() == {
                "question": question["question"],
                **answer.json(),
            }
            assert "no-store" in archived.headers["Cache-Control"]
            assert len(requests) == 2
        assert (
            hub.get(thread + "/receipts", headers=headers).json()["items"][0][
                "query_id"
            ]
            == answer.headers[QUERY_ID_HEADER]
        )

        if skilled:
            with connect_hub_database(tmp_path / "control.db") as db:
                audit = db.execute(
                    "SELECT detail_json FROM hub_audit_events WHERE resource_id = ? AND action = 'enterprise.query'",
                    (answer.headers[QUERY_ID_HEADER],),
                ).fetchone()
                assert json.loads(audit[0])["project_skill"] == selected
            hub.post(
                skill_url + "/versions/1/withdraw",
                headers=admin,
                json={"revision": granted["revision"]},
            ).raise_for_status()
            assert (
                hub.post(
                    QUESTION, headers=headers, json=question, params=params
                ).status_code
                == 403
            )
            if archive:
                with connect_hub_database(tmp_path / "control.db") as db:
                    assert (
                        db.execute(
                            "SELECT COUNT(*) FROM hub_enterprise_project_history"
                        ).fetchone()[0]
                        == 0
                    )

        hub.put(
            f"{ADMIN}/{project['id']}",
            headers=admin,
            json={
                **policy,
                "revision": 1,
                "member_ids": [],
            },
        ).raise_for_status()
        assert (
            hub.post(
                QUESTION, headers=headers, json=question, params=params
            ).status_code
            == 404
        )
        assert len(requests) == (2 if archive else 1)


def test_project_feature_flag_blocks_routes_and_requires_managed_model(
    tmp_path, configuration
):
    config, settings = configuration
    config.write_text(
        json.dumps({**settings, "project_workspaces_enabled": False})
    )
    with _client(tmp_path) as client:
        headers = _headers(_register(client, "owner"))
        assert not client.get("/api/hub/enterprise", headers=headers).json()[
            "project_workspaces_enabled"
        ]
        assert client.get(EMPLOYEE, headers=headers).status_code == 404
        assert client.get(ADMIN, headers=headers).status_code == 404
        assert (
            client.post(
                QUESTION,
                headers=headers,
                params={
                    "project_id": "a" * 32,
                    "project_session_id": "b" * 32,
                },
                json={"agent_id": "buyer", "question": "Status"},
            ).status_code
            == 404
        )
        assert not client.app.state.runtime_service.registry.list()
    config.write_text(json.dumps({**settings, "chat_model_id": None}))
    with pytest.raises(ValueError, match="Project workspaces require"):
        _client(tmp_path)


def test_project_connection_changes_require_republication(
    tmp_path, configuration
):
    config, settings = configuration
    with _client(tmp_path) as client:
        admin = _headers(_register(client, "owner"))
        user, token = _create_user(client, "alice")
        employee = _headers(token)
        project, input = _project(client, admin, user)
        _, thread = _session(client, project, employee)
    config.write_text(
        json.dumps(
            {
                **settings,
                "jira_endpoint": "https://gateway.example.test/mcp/another/jira/modern",
            }
        )
    )
    with _client(tmp_path) as client:
        assert client.get(EMPLOYEE, headers=employee).json() == {"items": []}
        assert (
            client.get(f"{thread}/note", headers=employee).status_code == 404
        )
        assert not client.get(ADMIN, headers=admin).json()["items"][0][
            "connection_matches"
        ]
        rebind = client.put(
            f"{ADMIN}/{project['id']}",
            headers=admin,
            json={**input, "revision": project["revision"]},
        )
        assert rebind.json()["connection_matches"]
        assert (
            client.get(f"{thread}/note", headers=employee).status_code == 404
        )
        _, fresh = _session(client, project, employee)
        assert client.get(f"{fresh}/note", headers=employee).json() == {
            "text": "",
            "revision": 0,
        }
