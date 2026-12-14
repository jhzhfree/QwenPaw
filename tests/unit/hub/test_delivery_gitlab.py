"""GitLab reads remain bound to the employee, project and delivery task."""

import base64
import json
from uuid import UUID

import httpx

from qwenpaw.hub.database import connect_hub_database
from tests.unit.hub.test_control_app import _client, _create_user, _headers, _register
from tests.unit.hub.test_enterprise_projects import ADMIN, EMPLOYEE, _project
from tests.unit.hub.test_enterprise_projects import configuration as configuration


def test_repository_progress_checks_scope_and_revocation(tmp_path, configuration):
    config, settings = configuration
    config.write_text(json.dumps({**settings, "project_delivery_enabled": True}))
    calls = []
    revoke = False
    p, employee_id = "", ""
    observed = "2026-12-14T00:00:00Z"

    def upstream(request):
        call = json.loads(request.content)
        token_body = request.headers["Authorization"].split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(token_body + "==="))
        assert claims["sub"] == f"qwenpaw-{UUID(hex=employee_id)}"
        assert claims["aud"] == settings["gitlab_endpoint"]
        params = call["params"]
        name = params["name"]
        asset = params["arguments"]["asset_id"]
        calls.append((name, asset))
        if name == "get_gitlab_project":
            result = {
                "asset_id": asset,
                "path": "acme/supplier" if asset == "101" else "acme/other",
                "name": "Supplier",
                "default_branch": "main",
                "archived": False,
            }
        elif name == "list_gitlab_merge_requests":
            result = {
                "asset_id": asset,
                "page": 1,
                "has_more": False,
                "merge_requests": [
                    {
                        "iid": "77",
                        "title": "Supplier filters",
                        "state": "opened",
                        "updated_at": observed,
                    }
                ],
            }
        else:
            assert name == "list_gitlab_pipelines"
            if revoke:
                with connect_hub_database(tmp_path / "control.db") as db:
                    db.execute(
                        "DELETE FROM hub_enterprise_project_members WHERE project_id = ? AND owner_user_id = ?",
                        (p, employee_id),
                    )
            result = {
                "asset_id": asset,
                "page": 1,
                "has_more": False,
                "pipelines": [
                    {
                        "id": "818",
                        "ref": "main",
                        "status": "success",
                        "updated_at": observed,
                    }
                ],
            }
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": call["id"],
                "result": {"structuredContent": result},
            },
        )

    with _client(
        tmp_path, enterprise_transport=httpx.MockTransport(upstream)
    ) as client:
        admin = _headers(_register(client, "owner"))
        user, token = _create_user(client, "engineer")
        employee_id = user.user_id
        headers = _headers(token)
        project, _ = _project(client, admin, user, resources={"gitlab": ["101", "202"]})
        p = project["id"]
        team = f"{ADMIN}/{p}/delivery/team"
        revision = client.get(team, headers=admin).raise_for_status().json()["revision"]
        client.put(
            team,
            headers=admin,
            json={
                "revision": revision,
                "members": [{"user_id": employee_id, "roles": ["engineering"]}],
            },
        ).raise_for_status()
        endpoint = f"{EMPLOYEE}/{p}/delivery/work"
        work = (
            client.post(
                endpoint,
                headers=headers,
                json={
                    "kind": "delivery",
                    "title": "Supplier filter",
                    "brief": "Read current repository activity",
                    "repository": "acme/supplier",
                    "target": "supplier-production",
                },
            )
            .raise_for_status()
            .json()
        )
        work_url = f"{endpoint}/{work['work_id']}"
        progress = f"{work_url}/gitlab"
        assert client.get(f"{progress}/999", headers=headers).status_code == 403
        assert client.get(f"{progress}/101", headers=admin).status_code == 404
        assert not calls
        assert client.get(f"{progress}/202", headers=headers).status_code == 403
        assert calls == [("get_gitlab_project", "202")]

        response = client.get(
            f"{progress}/101?view=merge_requests", headers=headers
        ).raise_for_status()
        assert response.headers["Cache-Control"] == "private, no-store"
        assert response.headers["X-QwenPaw-Enterprise-Query-Id"]
        assert response.json()["activity"]["merge_requests"][0]["iid"] == "77"
        pipelines = (
            client.get(f"{progress}/101", headers=headers).raise_for_status().json()
        )
        assert pipelines["activity"]["pipelines"][0]["id"] == "818"
        assert (
            client.get(work_url, headers=headers).raise_for_status().json()["revision"]
            == work["revision"]
        )

        revoke = True
        response = client.get(f"{progress}/101", headers=headers)
        assert response.status_code in (403, 404)
        assert "818" not in response.text
