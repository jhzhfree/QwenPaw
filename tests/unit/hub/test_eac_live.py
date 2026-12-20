"""Live Hub and EAC acceptance with scoped Jira and OA fixtures."""

from __future__ import annotations

import json
import os
import ssl
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import pytest
import uvicorn
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from qwenpaw.enterprise_chat import QUERY_PATH, TOOL_PATH, TURN_HEADER
from qwenpaw.hub.ad_auth import DirectoryIdentity
from qwenpaw.hub.enterprise import EnterpriseAccess
from tests.unit.hub.test_control_app import (
    _ProxyStream,
    _ad_session,
    _ad_session_with_reader,
    _client,
    _headers,
)

pytestmark = pytest.mark.skipif(
    not os.environ.get("QWENPAW_EAC_TEST_GATEWAY"),
    reason="requires EAC's disposable Jira and OA fixtures",
)


@contextmanager
def _issuer_listener(app, origin: str, cert: str):
    address = urlsplit(origin)
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host=address.hostname,
            port=address.port,
            ssl_certfile=cert,
            ssl_keyfile=os.environ["QWENPAW_EAC_TEST_KEY"],
            lifespan="off",
            log_level="warning",
        ),
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started:
            assert thread.is_alive() and time.monotonic() < deadline
            time.sleep(0.02)
        yield
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        assert not thread.is_alive()


def test_qwenpaw_employee_and_private_runtime_use_eac(tmp_path, monkeypatch):
    origin, gateway, cert = (
        os.environ[f"QWENPAW_EAC_TEST_{name}"]
        for name in ("ORIGIN", "GATEWAY", "CERT")
    )
    key_path, status_path = tmp_path / "issuer.pem", tmp_path / "workload.key"
    key_path.write_bytes(
        rsa.generate_private_key(
            public_exponent=65537,
            key_size=2048,
        ).private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )
    status_path.write_text(os.environ["QWENPAW_EAC_TEST_STATUS_SECRET"])
    oa, jira = gateway + "/mcp/qwenpaw/oa", gateway + "/mcp/qwenpaw/jira"
    config = tmp_path / "enterprise.json"
    config.write_text(
        json.dumps(
            {
                "issuer": origin + "/identity",
                "instance": "qwenpaw-acceptance",
                "signing_key_file": str(key_path),
                "workload_status_secret_file": str(status_path),
                "ca_file": cert,
                "jira_endpoint": jira,
                "oa_endpoint": oa,
                "oa_submit_only_enabled": True,
                "chat_tools_enabled": True,
            },
        ),
    )
    monkeypatch.setenv("QWENPAW_HUB_ENTERPRISE_CONFIG_FILE", str(config))
    turns = []

    async def runtime(request):
        assert request.url.path == f"/api/{QUERY_PATH}"
        turns.append(request.headers[TURN_HEADER])
        return httpx.Response(200, stream=_ProxyStream())

    with (
        _client(tmp_path, httpx.MockTransport(runtime)) as hub,
        _issuer_listener(hub.app, origin, cert),
        httpx.Client(
            base_url=gateway,
            verify=ssl.create_default_context(cafile=cert),
            trust_env=False,
        ) as eac,
    ):
        alice, lookup = _ad_session_with_reader(hub, monkeypatch, interval=0)
        alice_identity = lookup.return_value
        bob_identity = DirectoryIdentity(uuid4(), "bob@example.test", False)
        identities = {
            alice_identity.object_guid: alice_identity,
            bob_identity.object_guid: bob_identity,
        }
        lookup.side_effect = identities.get
        bob = _ad_session(hub, monkeypatch, bob_identity)
        employees = {"PLAT": _headers(alice), "FIN": _headers(bob)}
        users = {
            project: hub.get("/api/hub/me", headers=headers)
            .raise_for_status()
            .json()
            for project, headers in employees.items()
        }
        Path(os.environ["QWENPAW_EAC_TEST_SUBJECTS"]).write_text(
            json.dumps(
                {
                    project: "qwenpaw-employee-" + user["user_id"]
                    for project, user in users.items()
                },
            ),
        )

        def role(name):
            return _headers(os.environ[f"QWENPAW_EAC_TEST_{name.upper()}"])

        version = (
            eac.get("/admin/v1/state", headers=role("operator"))
            .raise_for_status()
            .json()["state"]["Version"]
        )

        def command(actor, action, expected=200, **fields):
            nonlocal version
            response = eac.post(
                "/admin/v1/commands",
                headers=role(actor),
                json={
                    "Action": action,
                    "Reason": "QwenPaw acceptance",
                    "Version": version,
                    **fields,
                },
            )
            assert response.status_code == expected, (action, response.text)
            if expected == 200:
                version += 1
            return response.json()

        examples = Path(os.environ["QWENPAW_EAC_TEST_EXAMPLES"])
        releases = {}
        for service in ("jira", "oa"):
            command(
                "author",
                "system",
                System={
                    "Code": service,
                    "Name": service,
                    "Owner": "ops",
                    "Category": "requests",
                    "Zone": "desk",
                    "Environment": "test",
                },
            )
            manifests = json.loads(
                (examples / service / "octop-manifests.json").read_text()
            )
            for manifest in manifests:
                release = command("author", "candidate", Manifest=manifest)[
                    "id"
                ]
                command("reviewer", "approve", ID=release)
                command("operator", "activate", ID=release)
                releases[(service, manifest["Tool"])] = release

        root = "/api/hub/enterprise"
        for project, headers in employees.items():
            settings = hub.get(root, headers=headers).raise_for_status().json()
            assert (
                settings["oa_read_only"]
                and not settings["oa_submit_only_enabled"]
            )
            client_id = settings["client_id"]
            instance = "qwenpaw-" + project.lower()
            command(
                "operator",
                "invite",
                ID=instance,
                Device={
                    "Agent": "qwenpaw-acceptance",
                    "Platform": "qwenpaw",
                    "App": "hub",
                    "Organization": "corp",
                    "Owner": project.lower(),
                    "Client": client_id,
                    "Subject": client_id,
                    "qwenpawEmployeeId": users[project]["user_id"],
                },
            )
            for (service, name), release in releases.items():
                account = project.lower() + (
                    "-account" if service == "jira" else "-oa"
                )
                grant = {
                    "Instance": instance,
                    "Release": release,
                    "Account": account,
                    "Action": "both",
                    "Expires": int(time.time()) + 300,
                }
                if name == "submit_oa_processing":
                    command("author", "subscribe", expected=403, Grant=grant)
                    continue
                subscription = command("author", "subscribe", Grant=grant)[
                    "id"
                ]
                command("reviewer", "grant", ID=subscription)

        for project, headers in employees.items():
            assert hub.get(
                root + "/jira/projects", headers=headers
            ).raise_for_status().json() == [
                {"key": project, "query": True, "recent": True},
            ]
            issue = {"project": project, "issue": f"{project}-42"}
            assert (
                hub.post(root + "/jira/query", headers=headers, json=issue)
                .raise_for_status()
                .json()["summary"]
                == f"{project} fixture issue"
            )
            recent = (
                hub.post(
                    root + "/jira/query",
                    headers=headers,
                    json={"project": project},
                )
                .raise_for_status()
                .json()
            )
            assert [item["issue_key"] for item in recent["issues"]] == [
                f"{project}-42"
            ]
            order = (
                hub.get(
                    root + f"/oa/work-orders/{project}-42", headers=headers
                )
                .raise_for_status()
                .json()
            )
            assert order == {
                "asset_id": f"{project}-42",
                "project": project,
                "title": f"{project} fixture order",
                "status": "PENDING",
                "version": 3,
            }

        alice_headers = employees["PLAT"]
        report = (
            hub.post(root + "/me/check", headers=alice_headers)
            .raise_for_status()
            .json()
        )
        assert report["checks"]["oa"] == {
            "status": "ready",
            "visible_tools": ["get_oa_work_order"],
        }
        assert (
            hub.post(
                root + "/jira/query",
                headers=alice_headers,
                json={"project": "FIN", "issue": "FIN-42"},
            ).status_code
            == 403
        )
        for order in ("FIN-42", "PLAT-99"):
            assert (
                hub.get(
                    root + f"/oa/work-orders/{order}", headers=alice_headers
                ).status_code
                == 403
            )
        assert (
            hub.post(
                root + "/oa/requests",
                headers=alice_headers,
                json={
                    "order_id": "PLAT-42",
                    "expected_version": 3,
                    "action": "COMPLETE",
                    "comment": "Checked",
                    "request_key": str(uuid4()),
                },
            ).status_code
            == 403
        )

        state = hub.app.state
        hub.post(
            f"/api/{QUERY_PATH}",
            headers=alice_headers,
            json={"agent_id": "main", "question": "Read PLAT-42"},
        ).raise_for_status()
        runtime_record = next(
            record
            for record in state.runtime_service.registry.list()
            if record.owner_user_id == users["PLAT"]["user_id"]
        )
        runtime_headers = {
            **_headers(state.model_catalog.issue_token(runtime_record)),
            TURN_HEADER: turns[0],
        }
        with TestClient(state.model_listener.app) as listener:
            assert (
                listener.post(
                    TOOL_PATH + "/jira",
                    headers=runtime_headers,
                    json={"project": "PLAT", "issue": "PLAT-42"},
                )
                .raise_for_status()
                .json()["issue_key"]
                == "PLAT-42"
            )
            assert (
                listener.post(
                    TOOL_PATH + "/oa",
                    headers=runtime_headers,
                    json={"order_id": "PLAT-42"},
                )
                .raise_for_status()
                .json()["version"]
                == 3
            )
            assert (
                listener.post(
                    TOOL_PATH + "/oa",
                    headers=runtime_headers,
                    json={"order_id": "FIN-42"},
                ).status_code
                == 403
            )

        access = EnterpriseAccess.from_environment()
        session = state.auth_service.verify_session(alice)
        assert access is not None and session is not None
        issued = access._token(session, jira, eac=True)
        ping = {"jsonrpc": "2.0", "id": "ping", "method": "ping"}
        assert (
            eac.post(oa, headers=_headers(issued), json=ping).status_code
            == 401
        )
        other_hub = EnterpriseAccess(
            access.settings.model_copy(update={"instance": "other-hub"})
        )
        other_token = other_hub._token(session, jira, eac=True)
        assert (
            eac.post(
                jira, headers=_headers(other_token), json=ping
            ).status_code
            == 401
        )
        oa_token = access._token(session, oa, eac=True)
        exposed = (
            eac.post(
                oa,
                headers=_headers(oa_token),
                json={**ping, "method": "tools/list"},
            )
            .raise_for_status()
            .json()
        )
        assert [item["name"] for item in exposed["result"]["tools"]] == [
            "get_oa_work_order"
        ]
        write = (
            eac.post(
                oa,
                headers=_headers(oa_token),
                json={
                    **ping,
                    "method": "tools/call",
                    "params": {
                        "name": "submit_oa_processing",
                        "arguments": {},
                    },
                },
            )
            .raise_for_status()
            .json()
        )
        assert write["result"]["structuredContent"] == {
            "code": "OA_ACCESS_DENIED"
        }

        command("operator", "block", ID="device/qwenpaw-fin")
        assert (
            hub.get(
                root + "/jira/projects", headers=employees["FIN"]
            ).status_code
            == 403
        )
        assert (
            hub.get(
                root + "/oa/work-orders/FIN-42", headers=employees["FIN"]
            ).status_code
            == 403
        )
        identities.pop(alice_identity.object_guid)
        assert (
            eac.post(jira, headers=_headers(issued), json=ping).status_code
            == 401
        )
