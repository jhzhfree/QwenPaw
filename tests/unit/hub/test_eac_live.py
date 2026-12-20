"""Live Hub and EAC acceptance with scoped Jira and OA fixtures."""

from __future__ import annotations

import json
import os
import ssl
import threading
import time
from concurrent.futures import ThreadPoolExecutor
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
from qwenpaw.hub.eac_oa import proof_thumbprint, sign_proof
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
    processing = os.environ.get("QWENPAW_EAC_TEST_PROCESSING") == "true"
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
                "eac_oa_processing_enabled": processing,
                "oa_submit_only_enabled": True,
                "chat_tools_enabled": True,
            },
        ),
    )
    monkeypatch.setenv("QWENPAW_HUB_ENTERPRISE_CONFIG_FILE", str(config))
    turns = []
    lost_submissions = []

    async def runtime(request):
        assert request.url.path == f"/api/{QUERY_PATH}"
        turns.append(request.headers[TURN_HEADER])
        return httpx.Response(200, stream=_ProxyStream())

    async def forward(request):
        async with httpx.AsyncClient(
            verify=ssl.create_default_context(cafile=cert),
            trust_env=False,
        ) as client:
            response = await client.post(
                request.url,
                headers=request.headers,
                content=await request.aread(),
            )
        args = json.loads(request.content).get("params", {})
        if (
            processing
            and not lost_submissions
            and response.is_success
            and args.get("name") == "submit_oa_processing"
            and args["arguments"]["work_order_id"] == "PLAT-42"
        ):
            reply = response.json()["result"]["structuredContent"]
            if reply.get("invocation_id"):
                lost_submissions.append(reply["invocation_id"])
                raise httpx.ReadError(
                    "accepted application response lost", request=request
                )
        return response

    with (
        _client(
            tmp_path,
            httpx.MockTransport(runtime),
            enterprise_transport=httpx.MockTransport(forward),
        ) as hub,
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
        if processing:
            policy = command(
                "author",
                "policyDraft",
                Policy={
                    "Environment": "test",
                    "Organization": "corp",
                    "MaxRisk": "R2",
                },
            )["id"]
            command("reviewer", "policyApprove", ID=policy)
            command("operator", "policyActivate", ID=policy)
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
            assert settings.get("oa_read_only", False) is not processing
            assert settings["oa_submit_only_enabled"] is processing
            assert (
                settings.get("eac_oa_processing_enabled", False) is processing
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
                    if not processing or project != "PLAT":
                        continue
                    command("operator", "enableQwenPawProof", ID=instance)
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
        if not processing:
            assert (
                hub.post(
                    root + "/oa/requests",
                    headers=alice_headers,
                    json=_application("PLAT-42"),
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

        revoked = None
        if processing:
            thumb = proof_thumbprint(access.jwk)
            bound = access._token(session, oa, eac=True, confirmation=thumb)
            proof = {
                "Authorization": f"DPoP {bound}",
                "DPoP": sign_proof(access.key, access.jwk, oa, bound),
            }
            eac.post(oa, headers=proof, json=ping).raise_for_status()
            assert eac.post(oa, headers=proof, json=ping).status_code == 401
            revoked = _check_approval(
                hub, eac, employees, role, lost_submissions
            )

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
        if revoked:
            _wait_job(eac, role, revoked, "DENIED")


def _application(order: str, action: str = "COMPLETE") -> dict:
    return {
        "order_id": order,
        "expected_version": 3,
        "action": action,
        "comment": "Checked",
        "request_key": str(uuid4()),
    }


def _job(eac, role, invocation_id: str) -> dict:
    jobs = (
        eac.get("/admin/v1/jobs", headers=role("reviewer"))
        .raise_for_status()
        .json()
    )
    return next(row for row in jobs if row["id"] == invocation_id)


def _wait_job(eac, role, invocation_id: str, status: str) -> dict:
    deadline = time.monotonic() + 15
    while True:
        job = _job(eac, role, invocation_id)
        if job["status"] == status:
            return job
        assert time.monotonic() < deadline, job
        time.sleep(0.1)


def _check_approval(hub, eac, employees, role, lost_submissions) -> str:
    root = "/api/hub/enterprise/oa"
    alice, bob = employees["PLAT"], employees["FIN"]

    def submit(original, headers=alice):
        return hub.post(root + "/requests", headers=headers, json=original)

    def status(original, headers=alice):
        return hub.get(
            root + "/requests/" + original["request_key"], headers=headers
        )

    def decide(invocation_id, action="approve", actor="reviewer"):
        job = _job(eac, role, invocation_id)
        return eac.post(
            "/admin/v1/decisions",
            headers=role(actor),
            json={
                "ID": invocation_id,
                "Action": action,
                "Digest": job["digest"],
                "Reason": "QwenPaw approval acceptance",
            },
        )

    assert submit(_application("FIN-42")).status_code == 403
    assert submit(_application("PLAT-99")).status_code == 403
    assert submit(_application("FIN-42"), headers=bob).status_code == 403
    assert (
        submit({**_application("PLAT-42"), "expected_version": 4}).status_code
        == 409
    )

    original = _application("PLAT-42")
    assert submit(original).status_code == 502
    (invocation,) = lost_submissions
    pending = status(original).raise_for_status().json()
    assert pending["state"] == "PENDING" and pending["id"] == invocation
    assert pending["expires_at"]
    assert status(original, headers=bob).status_code == 404
    assert submit({**original, "comment": "Different"}).status_code == 409
    assert (
        submit({**_application("PLAT-42"), "comment": "Different"}).status_code
        == 409
    )
    assert submit(original).raise_for_status().json()["id"] == invocation
    assert (
        submit(_application("PLAT-42")).raise_for_status().json()["id"]
        == invocation
    )
    assert decide(invocation, actor="author").status_code == 403
    assert (
        hub.get(root + "/work-orders/PLAT-42", headers=alice)
        .raise_for_status()
        .json()["version"]
        == 3
    )
    decide(invocation).raise_for_status()
    _wait_job(eac, role, invocation, "SUCCESS")
    completed = status(original).raise_for_status().json()
    assert completed["state"] == "SUCCEEDED" and completed["receipt_id"] > 0
    assert completed["receipt"] == {"outcome": "APPLIED"}
    assert submit(original).raise_for_status().json() == completed
    receipt = (
        hub.get(
            root + "/requests/" + original["request_key"] + "/status-receipt",
            headers=alice,
        )
        .raise_for_status()
        .json()
    )
    assert (
        receipt["approval_id"] == invocation
        and receipt["receipt_id"] == completed["receipt_id"]
    )

    lost = _application("PLAT-43", "RETURN")
    lost_id = submit(lost).raise_for_status().json()["id"]
    decide(lost_id).raise_for_status()
    _wait_job(eac, role, lost_id, "UNKNOWN")
    assert status(lost).raise_for_status().json()["state"] == "UNKNOWN"
    reconciled = status(lost).raise_for_status().json()
    assert (
        reconciled["state"] == "SUCCEEDED"
        and reconciled["receipt_id"] != completed["receipt_id"]
    )
    assert submit(lost).raise_for_status().json() == reconciled

    manual = _application("PLAT-45")
    with ThreadPoolExecutor(max_workers=4) as pool:
        duplicate_ids = {
            reply.raise_for_status().json()["id"]
            for reply in pool.map(submit, [manual] * 4)
        }
    (manual_id,) = duplicate_ids
    decide(manual_id).raise_for_status()
    _wait_job(eac, role, manual_id, "UNKNOWN")
    checked = (
        decide(manual_id, "reconcile", "operator").raise_for_status().json()
    )
    assert checked["status"] == "SUCCESS"
    assert (
        status(manual).raise_for_status().json()["receipt_id"]
        == checked["receipt"]
    )

    revoked = submit(_application("PLAT-44")).raise_for_status().json()["id"]
    decide(revoked).raise_for_status()
    return revoked
