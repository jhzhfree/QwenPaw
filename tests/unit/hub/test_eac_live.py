"""Live Hub and EAC acceptance with scoped Jira, OA and GitLab fixtures."""

from __future__ import annotations

import json
import os
import sqlite3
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

from qwenpaw.enterprise_chat import (
    MANAGED_QUERY_CONTRACT,
    QUERY_CONTRACT_HEADER,
    QUERY_CONTRACT_PATH,
    QUERY_PATH,
    TOOL_PATH,
    TURN_HEADER,
)
from qwenpaw.hub import delivery_execution
from qwenpaw.hub.ad_auth import DirectoryIdentity
from qwenpaw.hub.eac_oa import proof_thumbprint, sign_proof
from qwenpaw.hub.employee_preferences import (
    GitLabFavoriteStore,
    JiraBookmarkStore,
)
from qwenpaw.hub.enterprise import EnterpriseAccess
from tests.unit.hub.test_control_app import (
    _ProxyStream,
    _ad_session,
    _ad_session_with_reader,
    _client,
    _headers,
)
from tests.unit.hub.test_delivery_execution import (
    COMMIT,
    FILE,
    _wait,
)
from tests.unit.hub.test_delivery_subtasks import _answer
from tests.unit.hub.test_enterprise_projects import (
    ADMIN,
    EMPLOYEE,
    _project,
    configuration as configuration,
)

pytestmark = pytest.mark.skipif(
    not os.environ.get("QWENPAW_EAC_TEST_GATEWAY"),
    reason="requires EAC's disposable business system fixtures",
)

GITLAB_PROJECTS = {"PLAT": "101", "FIN": "202"}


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


def test_qwenpaw_employee_and_private_runtime_use_eac(
    tmp_path, monkeypatch, configuration
):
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
    gitlab = gateway + "/mcp/qwenpaw/gitlab"
    legacy_jira = "https://legacy.example.test/mcp/acme/jira/modern"
    legacy_gitlab = "https://legacy.example.test/mcp/acme/gitlab/modern"
    gitlab_test = gateway + "/mcp/qwenpaw/gitlab-test"
    gitlab_change = gateway + "/mcp/qwenpaw/gitlab-change"
    config, defaults = configuration
    test_delivery = {}
    if processing:
        monkeypatch.setattr(delivery_execution, "_POLL_SECONDS", 1)
        test_delivery = {
            "gateway_cutover": {
                "gitlab": {"legacy": legacy_gitlab, "eac": gitlab},
            },
            "gitlab_test_endpoint": gitlab_test,
            "gitlab_change_endpoint": gitlab_change,
            "gitlab_browse_url": "https://git.example.test",
            "chat_model_id": defaults["chat_model_id"],
            "project_workspaces_enabled": True,
            "project_delivery_enabled": True,
            "project_delivery_gitlab_execution_enabled": True,
        }
    config.write_text(
        json.dumps(
            {
                "issuer": origin + "/identity",
                "instance": "qwenpaw-acceptance",
                "signing_key_file": str(key_path),
                "workload_status_secret_file": str(status_path),
                "ca_file": cert,
                "jira_endpoint": jira,
                "jira_bookmark_import_from": legacy_jira,
                "gitlab_read_endpoint": gitlab,
                "gitlab_favorite_import_from": legacy_gitlab,
                "oa_endpoint": oa,
                "eac_oa_processing_enabled": processing,
                "oa_submit_only_enabled": True,
                "oa_withdrawal_enabled": processing,
                "oa_timeline_enabled": processing,
                "oa_reconciliation_request_enabled": processing,
                "chat_tools_enabled": True,
                **test_delivery,
            },
        ),
    )
    monkeypatch.setenv("QWENPAW_HUB_ENTERPRISE_CONFIG_FILE", str(config))
    turns = []
    lost_submissions = []

    async def runtime(request):
        if request.url.path == f"/api/{QUERY_CONTRACT_PATH}":
            assert request.method == "GET"
            return httpx.Response(
                204, headers={QUERY_CONTRACT_HEADER: MANAGED_QUERY_CONTRACT}
            )
        assert request.url.path == f"/api/{QUERY_PATH}"
        turns.append(request.headers[TURN_HEADER])
        return httpx.Response(200, stream=_ProxyStream())

    async def forward(request):
        assert str(request.url).startswith(gateway + "/mcp/qwenpaw/")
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
        admin = None
        if processing:
            admin_identity = DirectoryIdentity(
                uuid4(), "admin@example.test", True
            )
            identities[admin_identity.object_guid] = admin_identity
            admin = _headers(_ad_session(hub, monkeypatch, admin_identity))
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
        systems = [
            ("jira", "jira", "octop"),
            ("oa", "oa", "octop"),
            ("gitlab", "gitlab", "qwenpaw"),
        ]
        if processing:
            systems.append(("gitlab-test", "gitlab", "qwenpaw-test"))
            systems.append(("gitlab-change", "gitlab", "qwenpaw-change"))
        for service, directory, platform in systems:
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
                (
                    examples / directory / f"{platform}-manifests.json"
                ).read_text()
            )
            if service == "jira":
                manifests.extend(
                    json.loads(
                        (
                            examples / "jira" / "qwenpaw-search-manifests.json"
                        ).read_text()
                    )
                )
            for manifest in manifests:
                release = command("author", "candidate", Manifest=manifest)[
                    "id"
                ]
                command("reviewer", "approve", ID=release)
                command("operator", "activate", ID=release)
                releases[(service, manifest["Tool"])] = release

        root = "/api/hub/enterprise"
        gitlab_root = root + "/gitlab"
        gitlab_grants = {}
        jira_search_grants = {}
        for project, headers in employees.items():
            settings = hub.get(root, headers=headers).raise_for_status().json()
            assert settings["gitlab"] is True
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
                if (
                    service in {"gitlab-test", "gitlab-change"}
                    and project != "PLAT"
                ):
                    continue
                suffix = {
                    "jira": "-account",
                    "oa": "-oa",
                    "gitlab": "-gitlab",
                    "gitlab-test": "-gitlab-test",
                    "gitlab-change": "-gitlab-change",
                }
                account = project.lower() + suffix[service]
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
                if service == "gitlab":
                    gitlab_grants[project, name] = subscription
                if name == "search_jira_issues":
                    jira_search_grants[project] = subscription

        for project, headers in employees.items():
            assert hub.get(
                root + "/jira/projects", headers=headers
            ).raise_for_status().json() == [
                {
                    "key": project,
                    "query": True,
                    "recent": True,
                    "search": True,
                },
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
            _check_jira_search(hub, root + "/jira/search", headers, project)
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
            _check_gitlab_queries(hub, gitlab_root, headers, project)

        alice_headers = employees["PLAT"]
        settings = (
            hub.get(root, headers=alice_headers).raise_for_status().json()
        )
        assert settings["jira_bookmark_import_enabled"]
        assert settings["gitlab_favorite_import_enabled"]
        assert settings["oa_timeline_enabled"] is processing
        assert settings["oa_withdrawal_enabled"] is processing
        assert settings["oa_reconciliation_request_enabled"] is processing
        scope = f"{origin}/identity\nqwenpaw-acceptance\n"
        old_bookmarks = JiraBookmarkStore(
            tmp_path / "control.db", scope + legacy_jira
        )
        old_favorites = GitLabFavoriteStore(
            tmp_path / "control.db", scope + legacy_gitlab
        )
        for key in ("PLAT-42", "FIN-42"):
            old_bookmarks.save(users["PLAT"]["user_id"], key)
        for project in ("101", "202"):
            old_favorites.save(users["PLAT"]["user_id"], project)
        old_bookmarks.save(users["FIN"]["user_id"], "FIN-42")
        old_favorites.save(users["FIN"]["user_id"], "202")
        for project, issue, git in (
            ("PLAT", "PLAT-42", "101"),
            ("FIN", "FIN-42", "202"),
        ):
            headers = employees[project]
            for added in (1, 0):
                assert hub.post(
                    root + "/jira/bookmarks/import",
                    headers=headers,
                ).raise_for_status().json() == {
                    "added": added,
                    "unconfirmed": 0,
                }
                assert hub.post(
                    gitlab_root + "/favorites/import", headers=headers
                ).raise_for_status().json() == {"added": added}
            bookmarks = (
                hub.get(
                    root + "/jira/bookmarks",
                    headers=headers,
                )
                .raise_for_status()
                .json()
            )
            favorites = (
                hub.get(gitlab_root + "/favorites", headers=headers)
                .raise_for_status()
                .json()
            )
            assert [row["issue_key"] for row in bookmarks["items"]] == [issue]
            assert [row["project_id"] for row in favorites["items"]] == [git]
            hub.post(
                root + f"/jira/bookmarks/{issue}/open", headers=headers
            ).raise_for_status()
            hub.post(
                gitlab_root + f"/favorites/{git}/open", headers=headers
            ).raise_for_status()
        for values, status in (
            ({"project": "FIN", "updated_within_days": 30}, 403),
            (
                {"project": "PLAT", "updated_within_days": 90, "start_at": 50},
                502,
            ),
            (
                {"project": "PLAT", "updated_within_days": 90, "start_at": 60},
                502,
            ),
            ({"project": "PLAT", "updated_within_days": 14}, 422),
            ({"project": "PLAT", "start_at": 991}, 422),
        ):
            assert (
                hub.post(
                    root + "/jira/search", headers=alice_headers, json=values
                ).status_code
                == status
            )
        assert (
            hub.get(
                gitlab_root + "/projects/202",
                headers=alice_headers,
            ).status_code
            == 403
        )
        assert (
            hub.post(
                gitlab_root + "/pipelines",
                headers=alice_headers,
                json={
                    "project": "101",
                    "status": "failed",
                    "ref": "wrong-scope",
                },
            ).status_code
            == 502
        )
        report = (
            hub.post(root + "/me/check", headers=alice_headers)
            .raise_for_status()
            .json()
        )
        assert report["checks"]["oa"] == {
            "status": "ready",
            "visible_tools": ["get_oa_work_order"],
        }
        assert report["checks"]["gitlab"]["status"] == "ready"
        assert report["checks"]["gitlab"]["project_count"] == 1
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
                    TOOL_PATH + "/jira/projects", json={}
                ).status_code
                == 401
            )
            assert listener.post(
                TOOL_PATH + "/jira/projects", headers=runtime_headers, json={}
            ).raise_for_status().json() == {"projects": ["PLAT"]}
            page = (
                listener.post(
                    TOOL_PATH + "/jira/search",
                    headers=runtime_headers,
                    json={
                        "project": "PLAT",
                        "updated_within_days": 30,
                        "start_at": 10,
                    },
                )
                .raise_for_status()
                .json()
            )
            assert page["start_at"] == 10 and not page["has_more"]
            assert [issue["issue_key"] for issue in page["issues"]] == [
                "PLAT-52",
                "PLAT-53",
            ]
            for values, expected in (
                ({"project": "FIN"}, 403),
                ({"project": "PLAT", "updated_within_days": 14}, 422),
            ):
                assert (
                    listener.post(
                        TOOL_PATH + "/jira/search",
                        headers=runtime_headers,
                        json=values,
                    ).status_code
                    == expected
                )
            assert (
                listener.post(
                    TOOL_PATH + "/gitlab/project",
                    headers=runtime_headers,
                    json={"project": "101"},
                )
                .raise_for_status()
                .json()["path"]
                == "acme/project-101"
            )
            assert (
                listener.post(
                    TOOL_PATH + "/gitlab/merge-request",
                    headers=runtime_headers,
                    json={"project": "202", "iid": "5"},
                ).status_code
                == 403
            )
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
        for invalid in (
            {"start_at": -1},
            {"start_at": "10"},
            {"updated_within_days": 14},
        ):
            reply = (
                eac.post(
                    jira,
                    headers=_headers(issued),
                    json={
                        **ping,
                        "method": "tools/call",
                        "params": {
                            "name": "search_jira_issues",
                            "arguments": {"asset_id": "PLAT", **invalid},
                        },
                    },
                )
                .raise_for_status()
                .json()
            )
            assert reply["result"]["structuredContent"] == {
                "code": "INVALID_ARGUMENT"
            }
        assert (
            eac.post(oa, headers=_headers(issued), json=ping).status_code
            == 401
        )
        assert (
            eac.post(gitlab, headers=_headers(issued), json=ping).status_code
            == 401
        )
        gitlab_token = access._token(session, gitlab, eac=True)
        for name, arguments, code in (
            (
                "start_gitlab_test_pipeline",
                {"asset_id": "101"},
                "ASSET_UNAVAILABLE",
            ),
            (
                "list_gitlab_merge_requests",
                {"asset_id": "101", "page": 101},
                "INVALID_ARGUMENT",
            ),
        ):
            rejected = (
                eac.post(
                    gitlab,
                    headers=_headers(gitlab_token),
                    json={
                        **ping,
                        "method": "tools/call",
                        "params": {"name": name, "arguments": arguments},
                    },
                )
                .raise_for_status()
                .json()
            )
            assert rejected["result"]["structuredContent"] == {"code": code}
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

        pending_oa = None
        if processing:
            assert (
                eac.post(
                    gitlab_test,
                    headers=_headers(
                        access._token(session, gitlab_test, eac=True)
                    ),
                    json=ping,
                ).status_code
                == 401
            )
            _check_gitlab_test_delivery(
                hub,
                eac,
                role,
                admin,
                alice,
                bob,
                tmp_path / "control.db",
                legacy_gitlab,
                monkeypatch,
            )
            thumb = proof_thumbprint(access.jwk)
            bound = access._token(session, oa, eac=True, confirmation=thumb)
            proof = {
                "Authorization": f"DPoP {bound}",
                "DPoP": sign_proof(access.key, access.jwk, oa, bound),
            }
            eac.post(oa, headers=proof, json=ping).raise_for_status()
            assert eac.post(oa, headers=proof, json=ping).status_code == 401
            pending_oa = _check_approval(
                hub, eac, employees, role, lost_submissions
            )
            _check_oa_lifecycle(hub, eac, employees, role)

        command(
            "operator",
            "revoke",
            ID=gitlab_grants["PLAT", "get_gitlab_merge_request"],
        )
        assert (
            hub.get(gitlab_root + "/projects", headers=alice_headers)
            .raise_for_status()
            .json()[0]["merge_detail"]
            is False
        )
        assert (
            hub.get(
                gitlab_root + "/projects/101/merge-requests/5",
                headers=alice_headers,
            ).status_code
            == 403
        )
        for action, account in (
            ("discover", "fin-gitlab"),
            ("invoke", "plat-gitlab"),
        ):
            subscription = command(
                "author",
                "subscribe",
                Grant={
                    "Instance": "qwenpaw-plat",
                    "Release": releases["gitlab", "get_gitlab_merge_request"],
                    "Account": account,
                    "Action": action,
                    "Expires": int(time.time()) + 300,
                },
            )["id"]
            command("reviewer", "grant", ID=subscription)
        assert (
            hub.get(gitlab_root + "/projects", headers=alice_headers)
            .raise_for_status()
            .json()[0]["merge_detail"]
            is False
        )
        hub.get(
            gitlab_root + "/projects/101/merge-requests/5",
            headers=alice_headers,
        ).raise_for_status()
        command("operator", "revoke", ID=jira_search_grants["PLAT"])
        with TestClient(state.model_listener.app) as listener:
            assert listener.post(
                TOOL_PATH + "/jira/projects", headers=runtime_headers, json={}
            ).raise_for_status().json() == {"projects": []}
            assert (
                listener.post(
                    TOOL_PATH + "/jira/search",
                    headers=runtime_headers,
                    json={"project": "PLAT"},
                ).status_code
                == 403
            )
            listener.post(
                TOOL_PATH + "/jira",
                headers=runtime_headers,
                json={"project": "PLAT", "issue": "PLAT-42"},
            ).raise_for_status()
        assert hub.get(
            root + "/jira/projects", headers=alice_headers
        ).raise_for_status().json() == [
            {"key": "PLAT", "query": True, "recent": True}
        ]
        assert (
            hub.post(
                root + "/jira/search",
                headers=alice_headers,
                json={"project": "PLAT"},
            ).status_code
            == 403
        )
        hub.post(
            root + "/jira/query",
            headers=alice_headers,
            json={"project": "PLAT", "issue": "PLAT-42"},
        ).raise_for_status()
        for action, account in (
            ("discover", "fin-account"),
            ("invoke", "plat-account"),
        ):
            subscription = command(
                "author",
                "subscribe",
                Grant={
                    "Instance": "qwenpaw-plat",
                    "Release": releases["jira", "search_jira_issues"],
                    "Account": account,
                    "Action": action,
                    "Expires": int(time.time()) + 300,
                },
            )["id"]
            command("reviewer", "grant", ID=subscription)
        assert hub.get(
            root + "/jira/projects", headers=alice_headers
        ).raise_for_status().json() == [
            {"key": "PLAT", "query": True, "recent": True}
        ]
        command("operator", "block", ID="device/qwenpaw-fin")
        assert (
            hub.get(
                gitlab_root + "/projects/202", headers=employees["FIN"]
            ).status_code
            == 403
        )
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
        with TestClient(state.model_listener.app) as listener:
            assert (
                listener.post(
                    TOOL_PATH + "/jira/search",
                    headers=runtime_headers,
                    json={"project": "PLAT"},
                ).status_code
                == 401
            )
        assert (
            eac.post(
                gitlab, headers=_headers(gitlab_token), json=ping
            ).status_code
            == 401
        )
        assert (
            eac.post(jira, headers=_headers(issued), json=ping).status_code
            == 401
        )
        if pending_oa is not None:
            _decide_oa(eac, role, pending_oa).raise_for_status()
            assert _wait_job(eac, role, pending_oa, "DENIED")["receipt"] == 0


def _check_jira_search(hub, path, headers, project):
    for params, keys, more in (
        ({"updated_within_days": 30}, range(42, 52), True),
        ({"updated_within_days": 30, "start_at": 10}, range(52, 54), False),
        ({"updated_within_days": 30, "start_at": 20}, (), False),
        ({"updated_within_days": 7}, (42,), False),
        ({"updated_within_days": 90}, (42, 43), False),
        ({"start_at": 990}, range(1000, 1010), False),
    ):
        data = (
            hub.post(
                path, headers=headers, json={"project": project, **params}
            )
            .raise_for_status()
            .json()
        )
        assert data == {
            "asset_id": project,
            "start_at": params.get("start_at", 0),
            "has_more": more,
            "issues": [
                {
                    "issue_key": f"{project}-{key}",
                    "summary": f"{project} fixture issue",
                    "status": "Open",
                    "issue_type": "Task",
                }
                for key in keys
            ],
        }


def _check_gitlab_test_delivery(
    hub,
    eac,
    role,
    admin,
    alice,
    bob,
    database,
    legacy_endpoint,
    monkeypatch,
):
    auth = hub.app.state.auth_service
    qa = auth.verify_session(alice).user
    lead = auth.verify_session(bob).user
    qa_headers, lead_headers = _headers(alice), _headers(bob)
    project, _ = _project(hub, admin, qa, lead, resources={"gitlab": ["101"]})
    team = f"{ADMIN}/{project['id']}/delivery/team"

    def assign_team(include_qa=True, include_engineering=True):
        revision = (
            hub.get(team, headers=admin).raise_for_status().json()["revision"]
        )
        members = [{"user_id": lead.user_id, "roles": ["leader"]}]
        roles = []
        if include_qa:
            roles.append("qa")
        if include_engineering:
            roles.append("engineering")
        if roles:
            members.append({"user_id": qa.user_id, "roles": roles})
        hub.put(
            team,
            headers=admin,
            json={"revision": revision, "members": members},
        ).raise_for_status()

    assign_team()
    work = f"{EMPLOYEE}/{project['id']}/delivery/work"
    item = (
        hub.post(
            work,
            headers=lead_headers,
            json={
                "kind": "delivery",
                "title": "Test the approved change",
                "brief": "Run the registered test workflow",
                "repository": "101",
                "target": "production",
            },
        )
        .raise_for_status()
        .json()
    )
    path = f"{work}/{item['work_id']}/group/test-runs"

    def model(request):
        scope = json.loads(
            json.loads(request.content)["messages"][1]["content"]
        )
        assert scope["path"] == FILE
        return _answer(
            {
                "line": 3,
                "line_count": 2,
                "replacement": "DEFAULT_RATE = 2\nSURCHARGE = 1",
            }
        )

    hub.app.state.model_gateway.transport = httpx.MockTransport(model)
    change = {
        "mode": "change",
        "asset_id": "101",
        "file_path": FILE,
        "first_line": 3,
        "instruction": "Update the defaults",
    }
    assert (
        hub.post(
            path,
            headers=qa_headers,
            json={**change, "asset_id": "202", "request_id": uuid4().hex},
        ).status_code
        == 403
    )

    def queue(arguments):
        run = uuid4().hex
        for _ in range(2):
            response = hub.post(
                path, headers=qa_headers, json={**arguments, "request_id": run}
            )
            assert response.status_code == 202, response.text
        item = _wait(hub, path, lead_headers, run, "approval")
        identifier = item["approval_id"]
        job = _job(eac, role, identifier)
        assert item["approval_gateway"] == "eac"
        assert job["status"] == "PENDING_APPROVAL"
        assert job["project"] == "101" and job["owner"] == "plat"
        assert job["arguments"]["run_id"] == run
        if arguments["mode"] == "change":
            assert job["tool"] == "gitlab-change/commit_gitlab_test_change"
            assert job["arguments"]["base_sha"] == "a" * 40
            assert job["arguments"]["path"] == FILE
        else:
            assert job["tool"] == "gitlab-test/start_gitlab_test_pipeline"
            assert job["arguments"]["commit"] == COMMIT
        return run, job

    def approve(job):
        eac.post(
            "/admin/v1/decisions",
            headers=role("reviewer"),
            json={
                "ID": job["id"],
                "Digest": job["digest"],
                "Action": "approve",
                "Reason": "Verify test delivery",
            },
        ).raise_for_status()

    source, job = queue(change)
    approve(job)
    original = _wait(hub, path, lead_headers, source, "succeeded")
    assert original["evidence"]["commit"] == COMMIT
    assert original["evidence"]["branch"] == f"qwenpaw-test/{source}"

    stale, job = queue(change)
    approve(job)
    assert (
        _wait(hub, path, lead_headers, stale, "blocked")["reason"]
        == "approval_stale"
    )
    assert _job(eac, role, job["id"])["receipt"] == 0

    verify = {
        "mode": "verify",
        "asset_id": "101",
        "source_run": source,
        "instruction": "Verify the test deployment",
    }
    run, job = queue(verify)
    approve(job)
    complete = _wait(hub, path, lead_headers, run, "succeeded")
    assert complete["evidence"]["pipeline_id"] == "300"
    assert complete["evidence"]["environment"] == "test"
    assert complete["evidence"]["artifacts"] == [
        {
            "job_id": "88",
            "name": "reports.zip",
            "url": "https://git.example.test/acme/project-101/-/jobs/88/artifacts/download",
        }
    ]
    assert _job(eac, role, job["id"])["receipt"] == 300

    # Present a receipt from an original gateway without any EAC approval
    # for this run. The GitLab fixture already holds the external pipeline.
    legacy_run = uuid4().hex
    held = threading.Event()
    held.set()
    advance = delivery_execution.DeliveryExecutions._advance

    async def hold_import(executor, row):
        if row["run_id"] == legacy_run and held.is_set():
            executor._update(row, row["state"])
            return
        await advance(executor, row)

    with monkeypatch.context() as importing:
        importing.setattr(
            delivery_execution.DeliveryExecutions, "_advance", hold_import
        )
        hub.post(
            path,
            headers=qa_headers,
            json={**verify, "request_id": legacy_run},
        ).raise_for_status()
        _wait(hub, path, qa_headers, legacy_run, "submit")
        with sqlite3.connect(database) as db:
            assert (
                db.execute(
                    "UPDATE hub_delivery_test_runs SET eac_endpoint = NULL, legacy_endpoint = ?, "
                    "state = 'pipeline', observe_only = 1, evidence_json = ?, next_check = 0 "
                    "WHERE run_id = ? AND state = 'submit' AND submit_started = 0",
                    (
                        legacy_endpoint,
                        json.dumps(complete["evidence"]),
                        legacy_run,
                    ),
                ).rowcount
                == 1
            )
        access = EnterpriseAccess.from_environment()
        endpoint = access.gitlab_eac_endpoint("verify")
        bound = access._token(
            auth.verify_session(alice),
            endpoint,
            eac=True,
            confirmation=proof_thumbprint(access.jwk),
            gitlab_scope=(legacy_run, "101"),
            gitlab_observe=True,
            legacy_pipeline_id="300",
        )
        write = (
            eac.post(
                endpoint,
                headers={
                    "Authorization": f"DPoP {bound}",
                    "DPoP": sign_proof(
                        access.key, access.jwk, endpoint, bound
                    ),
                },
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "start_gitlab_test_pipeline",
                        "arguments": {
                            "asset_id": "101",
                            "run_id": legacy_run,
                            "branch": complete["evidence"]["branch"],
                            "commit": COMMIT,
                        },
                    },
                },
            )
            .raise_for_status()
            .json()
        )
        assert write["result"]["structuredContent"] == {
            "code": "ASSET_UNAVAILABLE"
        }
        held.clear()
        original_pipeline = _wait(
            hub, path, qa_headers, legacy_run, "succeeded"
        )
        assert original_pipeline["evidence"]["pipeline_id"] == "300"
        assert original_pipeline["evidence"]["monitor_gateway"] == "eac"
        jobs = (
            eac.get("/admin/v1/jobs", headers=role("reviewer"))
            .raise_for_status()
            .json()
        )
        assert all(
            (row.get("arguments") or {}).get("run_id") != legacy_run
            for row in jobs
        )

    run, job = queue(verify)
    approve(job)
    failed = _wait(hub, path, lead_headers, run, "failed")
    assert failed["reason"] == "script_failure"
    assert failed["evidence"]["deploy_state"] == "created"

    run, job = queue(verify)
    assign_team(include_qa=False)
    approve(job)
    assert (
        _wait(hub, path, lead_headers, run, "blocked")["reason"]
        == "access_changed"
    )
    assert _wait_job(eac, role, job["id"], "DENIED")["receipt"] == 0
    run, job = queue(change)
    assign_team(include_qa=False, include_engineering=False)
    approve(job)
    assert (
        _wait(hub, path, lead_headers, run, "blocked")["reason"]
        == "access_changed"
    )
    assert _wait_job(eac, role, job["id"], "DENIED")["receipt"] == 0


def _check_gitlab_queries(hub, root, headers, project):
    asset = GITLAB_PROJECTS[project]
    assert hub.get(
        root + "/projects", headers=headers
    ).raise_for_status().json() == [
        {
            "project_id": asset,
            "summary": True,
            "merge_requests": True,
            "merge_detail": True,
            "pipelines": True,
        }
    ]
    asset_url = root + f"/projects/{asset}"
    assert hub.get(asset_url, headers=headers).raise_for_status().json() == {
        "asset_id": asset,
        "path": f"acme/project-{asset}",
        "name": f"Fixture {asset}",
        "default_branch": "main",
        "archived": False,
    }
    for page, state, count, more in (
        (1, "opened", 1, True),
        (2, "opened", 0, False),
        (1, "merged", 1, False),
    ):
        result = (
            hub.post(
                root + "/merge-requests",
                headers=headers,
                json={"project": asset, "state": state, "page": page},
            )
            .raise_for_status()
            .json()
        )
        assert (result["page"], result["has_more"]) == (page, more)
        assert [row["state"] for row in result["merge_requests"]] == [
            state
        ] * count
    detail = (
        hub.get(asset_url + "/merge-requests/5", headers=headers)
        .raise_for_status()
        .json()
    )
    assert detail["iid"] == "5" and detail["draft"] is True
    assert detail["source_branch"] == "feature/check"
    assert "description" not in detail and "subject" not in detail
    pipelines = (
        hub.post(
            root + "/pipelines",
            headers=headers,
            json={"project": asset, "status": "failed", "ref": "main"},
        )
        .raise_for_status()
        .json()
    )
    assert len(pipelines["pipelines"]) == 1
    row = pipelines["pipelines"][0]
    assert (row["id"], row["status"], row["ref"]) == ("18", "failed", "main")
    assert "variables" not in row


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


def _decide_oa(eac, role, invocation_id, action="approve", actor="reviewer"):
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


def _check_approval(hub, eac, employees, role, lost_submissions) -> str:
    root = "/api/hub/enterprise/oa"
    alice, bob = employees["PLAT"], employees["FIN"]

    def submit(original, headers=alice):
        return hub.post(root + "/requests", headers=headers, json=original)

    def status(original, headers=alice):
        return hub.get(
            root + "/requests/" + original["request_key"], headers=headers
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
    assert _decide_oa(eac, role, invocation, actor="author").status_code == 403
    assert (
        hub.get(root + "/work-orders/PLAT-42", headers=alice)
        .raise_for_status()
        .json()["version"]
        == 3
    )
    _decide_oa(eac, role, invocation).raise_for_status()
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
    _decide_oa(eac, role, lost_id).raise_for_status()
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
    _decide_oa(eac, role, manual_id).raise_for_status()
    _wait_job(eac, role, manual_id, "UNKNOWN")
    checked = (
        _decide_oa(eac, role, manual_id, "reconcile", "operator")
        .raise_for_status()
        .json()
    )
    assert checked["status"] == "SUCCESS"
    assert (
        status(manual).raise_for_status().json()["receipt_id"]
        == checked["receipt"]
    )

    return submit(_application("PLAT-44")).raise_for_status().json()["id"]


def _check_oa_lifecycle(hub, eac, employees, role):
    root = "/api/hub/enterprise/oa/requests"
    alice, bob = employees["PLAT"], employees["FIN"]

    def submit(application):
        return hub.post(root, headers=alice, json=application)

    def request(application, suffix="", *, method="POST", headers=alice):
        return hub.request(
            method,
            root + "/" + application["request_key"] + suffix,
            headers=headers,
        )

    def timeline(application):
        history = (
            request(application, "/timeline", method="GET")
            .raise_for_status()
            .json()
        )
        assert all(set(row) == {"event", "at"} for row in history["events"])
        return [row["event"] for row in history["events"]]

    def linked(application):
        return {
            **_application(application["order_id"], application["action"]),
            "retry_of": application["request_key"],
            "comment": "Reviewed the original result",
        }

    application = _application("PLAT-46")
    invocation = submit(application).raise_for_status().json()["id"]
    assert timeline(application) == ["SUBMITTED"]
    for path, method in (
        ("/withdraw", "POST"),
        ("/timeline", "GET"),
        ("/request-reconciliation", "POST"),
    ):
        assert (
            request(application, path, method=method, headers=bob).status_code
            == 404
        )
    assert request(application, "/request-reconciliation").status_code == 409
    for _ in range(2):
        cancelled = request(application, "/withdraw").raise_for_status().json()
        assert (cancelled["id"], cancelled["state"]) == (
            invocation,
            "WITHDRAWN",
        )
    assert timeline(application) == ["SUBMITTED", "WITHDRAWN"]
    assert _decide_oa(eac, role, invocation).status_code == 409
    assert (
        submit(application).raise_for_status().json()["state"] == "WITHDRAWN"
    )
    renewed = linked(application)
    second = submit(renewed).raise_for_status().json()["id"]
    assert second != invocation
    assert submit(renewed).raise_for_status().json()["id"] == second
    assert submit(linked(application)).status_code == 409
    _decide_oa(eac, role, second).raise_for_status()
    _wait_job(eac, role, second, "SUCCESS")
    assert request(renewed, "/withdraw").status_code == 409
    assert timeline(renewed) == [
        "SUBMITTED",
        "APPROVED",
        "EXECUTION_STARTED",
        "RECEIPT_RECORDED",
    ]
    assert (
        request(renewed, "/status-receipt?include_timeline=true", method="GET")
        .raise_for_status()
        .json()["approval_id"]
        == second
    )

    missing = _application("PLAT-47")
    uncertain = submit(missing).raise_for_status().json()["id"]
    _decide_oa(eac, role, uncertain).raise_for_status()
    _wait_job(eac, role, uncertain, "UNKNOWN")
    assert request(missing, "/withdraw").status_code == 409
    marker = (
        request(missing, "/request-reconciliation").raise_for_status().json()
    )
    assert (
        marker["state"] == "UNKNOWN" and marker["reconciliation_requested_at"]
    )
    assert (
        request(missing, "/request-reconciliation").raise_for_status().json()
        == marker
    )
    queue = (
        eac.get(
            "/admin/v1/jobs?oa_reconciliation=requested",
            headers=role("operator"),
        )
        .raise_for_status()
        .json()
    )
    assert [(row["id"], row["status"]) for row in queue] == [
        (uncertain, "UNKNOWN")
    ]
    assert "RECONCILIATION_REQUESTED" in timeline(missing)
    replacement = linked(missing)
    assert submit(replacement).status_code == 409
    assert _decide_oa(
        eac, role, uncertain, "reconcile", "operator"
    ).raise_for_status().json() == {"status": "UNKNOWN"}
    assert _job(eac, role, uncertain)["receipt"] == 0
    resolved = (
        _decide_oa(eac, role, uncertain, "reconcile", "operator")
        .raise_for_status()
        .json()
    )
    assert resolved == {"status": "RECONCILED_NOT_APPLIED", "receipt": 0}
    current = request(missing, method="GET").raise_for_status().json()
    assert (current["state"], current["reconciliation"]) == (
        "RECONCILED",
        "NOT_APPLIED",
    )
    assert "RECONCILED_NOT_APPLIED" in timeline(missing)
    fresh = submit(replacement).raise_for_status().json()["id"]
    assert fresh != uncertain
    _decide_oa(eac, role, fresh).raise_for_status()
    _wait_job(eac, role, fresh, "SUCCESS")
