"""Project skill lifecycle, employee discovery, runtime scope and recovery."""

import json
import sqlite3

import httpx
import pytest
from pydantic import ValidationError

from qwenpaw.enterprise_chat import (
    MANAGED_QUERY_CONTRACT,
    PROJECT_CONTRACT_HEADER,
    PROJECT_QUERY_CONTRACT,
    PROJECT_SKILL_CONTRACT,
    QUERY_CONTRACT_HEADER,
    QUERY_CONTRACT_PATH,
    SKILL_CONTRACT_HEADER,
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
from tests.unit.hub.test_control_app import (
    _client,
    _create_user,
    _headers,
    _register,
)
from tests.unit.hub.test_enterprise_projects import (
    EMPLOYEE,
    QUESTION,
    _project,
    _session,
    configuration as configuration,
)

CATALOG = "/api/hub/admin/enterprise/project-skills"
DEFINITION = {
    "name": "Purchasing checks",
    "description": "Verify current supplier records",
    "instructions": "Report only the approved purchasing fields",
    "operations": ["jira", "gitlab/project"],
}


@pytest.fixture
def enabled(configuration):
    path, settings = configuration
    path.write_text(json.dumps({**settings, "project_skills_enabled": True}))


def _draft(hub, admin, definition=DEFINITION):
    response = hub.post(
        CATALOG, headers=admin, json={"revision": 0, "definition": definition}
    )
    assert response.status_code == 201, response.text
    return response.json()


def _change(hub, admin, skill, action, *, method="POST", **body):
    response = hub.request(
        method,
        f"{CATALOG}/{skill['id']}/{action}",
        headers=admin,
        json={"revision": skill["revision"], **body},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _discovery(hub, project, headers):
    return hub.get(f"{EMPLOYEE}/{project['id']}/skills", headers=headers)


def test_skill_drafts_versions_and_project_grants(tmp_path, enabled):
    with _client(tmp_path) as hub:
        admin = _headers(_register(hub, "owner"))
        alice, token = _create_user(hub, "alice")
        _, other = _create_user(hub, "bob")
        employee, colleague = _headers(token), _headers(other)
        first, _ = _project(hub, admin, alice, resources={"jira": ["OPS"]})
        second, _ = _project(
            hub,
            admin,
            alice,
            name="Engineering",
            resources={"gitlab": ["101"]},
        )
        assert hub.get(CATALOG, headers=employee).status_code == 403
        assert _discovery(hub, first, colleague).status_code == 404
        assert _discovery(hub, first, admin).status_code == 404
        assert (
            hub.post(
                CATALOG,
                headers=admin,
                json={
                    "revision": 0,
                    "definition": {**DEFINITION, "operations": ["oa/write"]},
                },
            ).status_code
            == 422
        )

        initial = _draft(
            hub,
            admin,
            {**DEFINITION, "operations": ["jira", "gitlab/project", "jira"]},
        )
        assert initial["draft"]["operations"] == ["gitlab/project", "jira"]
        assert initial["versions"]["items"] == []
        path = f"{CATALOG}/{initial['id']}"
        first_grant = "projects/" + first["id"]
        second_grant = "projects/" + second["id"]
        assert (
            hub.put(
                f"{path}/{first_grant}",
                headers=admin,
                json={"revision": 1, "mode": "latest"},
            ).status_code
            == 409
        )
        old = _change(hub, admin, initial, "publish")
        assert (
            _change(hub, admin, old, "publish")["revision"] == old["revision"]
        )
        assert _discovery(hub, first, employee).json() == {"items": []}
        current = _change(
            hub, admin, old, first_grant, method="PUT", mode="latest"
        )
        current = _change(
            hub,
            admin,
            current,
            second_grant,
            method="PUT",
            mode="fixed",
            version=1,
        )
        assert (
            _change(
                hub,
                admin,
                current,
                second_grant,
                method="PUT",
                mode="fixed",
                version=1,
            )
            == current
        )
        first_visible = _discovery(hub, first, employee)
        assert "no-store" in first_visible.headers["Cache-Control"]
        [first_skill] = first_visible.json()["items"]
        assert (
            first_skill["operations"] == ["jira"]
            and first_skill["version"] == 1
        )
        assert "instructions" not in first_skill
        assert _discovery(hub, second, employee).json()["items"][0][
            "operations"
        ] == ["gitlab/project"]
        selected = {"id": initial["id"], "version": 1}
        base, original = _session(hub, first, employee, skill=selected)
        assert (
            hub.get(base, headers=employee).json()["items"][0]["skill"][
                "version"
            ]
            == 1
        )

        updated = {
            **DEFINITION,
            "instructions": "Summarize approvals and report what is missing",
        }
        current = _change(
            hub, admin, current, "draft", method="PUT", definition=updated
        )
        assert (
            hub.put(
                path + "/draft",
                headers=admin,
                json={"revision": 1, "definition": DEFINITION},
            ).status_code
            == 409
        )
        assert (
            _discovery(hub, first, employee).json()["items"][0]["version"] == 1
        )
        current = _change(hub, admin, current, "publish")
        assert (
            hub.get(path + "/versions/1", headers=admin).json()["definition"][
                "instructions"
            ]
            == DEFINITION["instructions"]
        )
        assert (
            hub.get(path + "/versions/2", headers=admin).json()["definition"][
                "instructions"
            ]
            == updated["instructions"]
        )
        assert (
            _discovery(hub, first, employee).json()["items"][0]["version"] == 2
        )
        assert (
            _discovery(hub, second, employee).json()["items"][0]["version"]
            == 1
        )
        assert hub.get(original + "/note", headers=employee).status_code == 200
        assert (
            hub.post(
                base,
                headers=employee,
                json={
                    "agent_id": "buyer",
                    "title": "Stale",
                    "skill": selected,
                },
            ).status_code
            == 403
        )
        _, newer = _session(
            hub, first, employee, skill={**selected, "version": 2}
        )
        current = _change(hub, admin, current, "versions/2/withdraw")
        assert _discovery(hub, first, employee).json() == {"items": []}
        assert hub.get(newer + "/note", headers=employee).status_code == 403
        assert hub.get(original + "/note", headers=employee).status_code == 200
        assert hub.delete(newer, headers=colleague).status_code == 404
        assert hub.delete(newer, headers=employee).status_code == 204

        current = _change(hub, admin, current, "versions/1/copy-to-draft")
        current = _change(hub, admin, current, "publish")
        assert (
            _discovery(hub, first, employee).json()["items"][0]["version"] == 3
        )
        assert hub.get(path + "/versions?before=3", headers=admin).json()[
            "items"
        ][0]["withdrawn_at"]
        current = _change(
            hub, admin, current, first_grant, method="PUT", mode="disabled"
        )
        _change(hub, admin, current, first_grant, method="PUT", mode="latest")
        assert hub.get(original + "/note", headers=employee).status_code == 403
        assert (
            _discovery(hub, second, employee).json()["items"][0]["version"]
            == 1
        )


def test_skill_runtime_contract_and_grant_revocation_during_a_read(
    tmp_path, enabled
):
    calls = []
    modern_runtime = False
    revoke = False

    async def runtime(request):
        if request.url.path == f"/api/{QUERY_CONTRACT_PATH}":
            headers = {
                QUERY_CONTRACT_HEADER: MANAGED_QUERY_CONTRACT,
                PROJECT_CONTRACT_HEADER: PROJECT_QUERY_CONTRACT,
            }
            if modern_runtime:
                headers[SKILL_CONTRACT_HEADER] = PROJECT_SKILL_CONTRACT
            return httpx.Response(204, headers=headers)
        await request.aread()
        calls.append("runtime")
        state = hub.app.state
        signed = request.headers[TURN_HEADER]
        claims = state.auth_service.read_token_payload(signed)
        assert claims["operations"] == ["gitlab/project", "jira"]
        assert DEFINITION["instructions"] not in str(claims)
        runtime_record = next(
            row
            for row in state.runtime_service.registry.list()
            if row.owner_user_id == alice.user_id
        )
        credential = state.model_catalog.issue_token(runtime_record)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=state.model_listener.app),
            base_url="http://listener.test",
            headers={**_headers(credential), TURN_HEADER: signed},
        ) as listener:
            context = await listener.get(f"{TOOL_PATH}/project-context")
            assert (
                context.json()["skill_instructions"]
                == DEFINITION["instructions"]
            )
            assert (
                await listener.post(
                    f"{TOOL_PATH}/gitlab/pipelines", json={"project": "101"}
                )
            ).status_code == 403
            for operation, body in (
                ("jira/projects", {}),
                ("jira/search", {"project": "OPS"}),
            ):
                assert (
                    await listener.post(f"{TOOL_PATH}/{operation}", json=body)
                ).status_code == 403
            assert (
                await listener.post(
                    f"{TOOL_PATH}/gitlab/project", json={"project": "999"}
                )
            ).status_code == 403
            data = await listener.post(
                f"{TOOL_PATH}/gitlab/project", json={"project": "101"}
            )
            assert data.status_code == (403 if revoke else 200)
        return httpx.Response(200, json={"answer": "Current supplier data"})

    def gateway(request):
        body = json.loads(request.content)
        assert body["params"]["name"] == "get_gitlab_project"
        calls.append("connector")
        if revoke:
            with connect_hub_database(tmp_path / "control.db") as db:
                db.execute(
                    "DELETE FROM hub_enterprise_skill_grants WHERE skill_id = ? AND project_id = ?",
                    (skill["id"], project["id"]),
                )
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": body["id"],
                "result": {
                    "structuredContent": {
                        "asset_id": "101",
                        "path": "buyer/supplier",
                        "name": "Supplier",
                        "default_branch": "main",
                        "archived": False,
                    }
                },
            },
        )

    with _client(
        tmp_path,
        httpx.MockTransport(runtime),
        enterprise_transport=httpx.MockTransport(gateway),
    ) as hub:
        admin = _headers(_register(hub, "owner"))
        alice, token = _create_user(hub, "alice")
        employee = _headers(token)
        project, _ = _project(
            hub, admin, alice, resources={"gitlab": ["101"], "jira": ["OPS"]}
        )
        skill = _change(hub, admin, _draft(hub, admin), "publish")
        skill = _change(
            hub,
            admin,
            skill,
            "projects/" + project["id"],
            method="PUT",
            mode="latest",
        )
        _, session = _session(
            hub, project, employee, skill={"id": skill["id"], "version": 1}
        )
        params = {
            "project_id": project["id"],
            "project_session_id": session.rsplit("/", 1)[1],
        }
        question = {
            "agent_id": "buyer",
            "question": "Show the supplier project",
        }
        assert (
            hub.post(
                QUESTION, headers=employee, params=params, json=question
            ).status_code
            == 503
        )
        assert not calls
        modern_runtime = True
        assert hub.post(
            QUESTION, headers=employee, params=params, json=question
        ).json() == {"answer": "Current supplier data"}
        assert calls == ["runtime", "connector"]
        revoke = True
        denied = hub.post(
            QUESTION, headers=employee, params=params, json=question
        )
        assert (
            denied.status_code == 403
            and "Current supplier data" not in denied.text
        )
        assert calls == ["runtime", "connector", "runtime", "connector"]


def test_skill_backup_restore_requires_review_and_republication(
    tmp_path, enabled
):
    with _client(tmp_path) as hub:
        admin = _headers(_register(hub, "owner"))
        alice, _ = _create_user(hub, "alice")
        project, _ = _project(hub, admin, alice, resources={"jira": ["OPS"]})
        skill = _change(hub, admin, _draft(hub, admin), "publish")
        _change(
            hub,
            admin,
            skill,
            "projects/" + project["id"],
            method="PUT",
            mode="latest",
        )

    saved, restored = tmp_path / "skill-backup", tmp_path / "skill-recovery"
    backup_control(tmp_path, saved)
    verify_control(saved)
    restore_control(saved, restored)
    with connect_hub_database(restored / "control.db") as db:
        assert (
            db.execute(
                "SELECT COUNT(*) FROM hub_enterprise_skill_grants"
            ).fetchone()[0]
            == 0
        )
        row = db.execute(
            "SELECT withdrawn_at, content_json FROM hub_enterprise_skill_versions"
        ).fetchone()
        assert (
            row["withdrawn_at"]
            and json.loads(row["content_json"])["instructions"]
            == DEFINITION["instructions"]
        )

    with connect_hub_database(tmp_path / "control.db") as db:
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "UPDATE hub_enterprise_skill_versions SET content_json = '{}' "
            )
        db.execute("UPDATE hub_enterprise_skills SET draft_json = '{}' ")
    with pytest.raises(MaintenanceError):
        backup_control(tmp_path, tmp_path / "invalid-skills")


def test_skill_flag_preserves_legacy_project_sessions(tmp_path, configuration):
    _, settings = configuration
    for overrides in (
        {"project_workspaces_enabled": False, "project_skills_enabled": True},
        {"project_skills_enabled": "true"},
    ):
        with pytest.raises(ValidationError):
            EnterpriseSettings.model_validate({**settings, **overrides})
    with _client(tmp_path) as hub:
        admin = _headers(_register(hub, "owner"))
        alice, token = _create_user(hub, "alice")
        employee = _headers(token)
        project, _ = _project(hub, admin, alice)
        base, session = _session(hub, project, employee)
        assert hub.get(CATALOG, headers=admin).status_code == 404
        assert _discovery(hub, project, employee).status_code == 404
        assert hub.get(session + "/note", headers=employee).status_code == 200
        assert (
            hub.post(
                base,
                headers=employee,
                json={
                    "title": "Unavailable",
                    "agent_id": "buyer",
                    "skill": {"id": "a" * 32, "version": 1},
                },
            ).status_code
            == 404
        )
