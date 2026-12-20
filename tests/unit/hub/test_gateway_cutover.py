"""Acceptance of an in-place gateway switch and rollback with durable receipts."""

import json
import sqlite3
from time import monotonic, sleep
from uuid import UUID, uuid4

import httpx
import jwt
import pytest

from qwenpaw.hub import delivery_execution
from tests.unit.hub.test_control_app import (
    _client,
    _create_user,
    _headers,
    _register,
)
from tests.unit.hub.test_delivery_execution import (
    COMMIT,
    FILE,
    SimulatedGateway,
    _wait,
)
from tests.unit.hub.test_delivery_subtasks import _answer
from tests.unit.hub.test_enterprise_projects import (
    ADMIN,
    EMPLOYEE,
    _project,
    configuration as configuration,
)

EAC = "https://eac.example.test/mcp/qwenpaw"
OA = "/api/hub/enterprise/oa/requests"
ARCHIVE = "/api/hub/admin/enterprise/legacy-archive"


def _settings(config, initial, *, use_eac, legacy_offline=False):
    config.write_text(
        json.dumps(
            {
                **initial,
                "gateway_cutover": {
                    **{
                        service: {
                            "legacy": initial[f"{service}_endpoint"],
                            "eac": f"{EAC}/{service}",
                        }
                        for service in ("jira", "oa", "gitlab")
                    },
                    "legacy_offline": legacy_offline,
                },
                "oa_submit_only_enabled": True,
                "oa_timeline_enabled": True,
                "project_delivery_enabled": True,
                "project_delivery_gitlab_execution_enabled": True,
                **(
                    {
                        "jira_endpoint": f"{EAC}/jira",
                        "oa_endpoint": f"{EAC}/oa",
                        "eac_oa_processing_enabled": True,
                        "gitlab_read_endpoint": f"{EAC}/gitlab",
                        "gitlab_change_endpoint": f"{EAC}/gitlab-change",
                        "gitlab_test_endpoint": f"{EAC}/gitlab-test",
                    }
                    if use_eac
                    else {}
                ),
            }
        )
    )


def _result(body, data, *, resource=False):
    result = (
        {"contents": [{"text": json.dumps(data)}]}
        if resource
        else {"structuredContent": data, "isError": False}
    )
    return httpx.Response(
        200, json={"jsonrpc": "2.0", "id": body["id"], "result": result}
    )


def _claims(request):
    return jwt.decode(
        request.headers["Authorization"].split()[1],
        options={"verify_signature": False},
    )


def _policy(hub, settings, user_id, **params):
    with open(
        settings["workload_status_secret_file"], encoding="utf-8"
    ) as secret:
        headers = _headers(secret.read().strip())
    path = f"/identity/v1/workloads/qwenpaw-{UUID(user_id)}/policy"
    return (
        hub.get(path, headers=headers, params=params)
        .raise_for_status()
        .json()["active"]
    )


def test_oa_history_and_duplicate_guard_survive_switch_and_rollback(
    tmp_path, configuration
):
    config, initial = configuration
    legacy, eac, submissions = {}, {}, []
    offline = False
    timeline_available = True
    unavailable_calls = []
    events = [{"event": "SUBMITTED", "at": "2026-10-01T09:00:00Z"}]

    def gateway(request):
        claims = _claims(request)
        assert claims["aud"] == str(request.url)
        call = json.loads(request.content)
        params = call["params"]
        if request.url.path == "/mcp/acme/oa/modern":
            if offline:
                unavailable_calls.append(call["method"])
                return httpx.Response(503)
            if call["method"] == "resources/read":
                resource, key = params["uri"].split("?key=")
                entry = legacy.get(key)
                if entry is None:
                    return httpx.Response(404)
                assert entry["subject"] == claims["sub"]
                status = entry["status"]
                if resource.endswith("/timeline"):
                    if not timeline_available:
                        return httpx.Response(503)
                    status = {**status, "events": events}
                return _result(call, status, resource=True)
            assert call["method"] == "io.enterprisemcp/writeRequests/submit"
            args = params["arguments"]
            key = args["request_key"]
            submissions.append(("legacy", key))
            entry = legacy.setdefault(
                key,
                {
                    "subject": claims["sub"],
                    "status": {
                        "id": str(uuid4()),
                        "asset": args["asset_id"],
                        "tool": "process_oa_work_order",
                        "state": "PENDING",
                    },
                },
            )
            return _result(call, entry["status"])

        assert (
            request.url.path == "/mcp/qwenpaw/oa" and request.headers["DPoP"]
        )
        args = params["arguments"]
        identity = (
            claims["sub"],
            args["work_order_id"],
            args["expected_version"],
        )
        if params["name"] == "submit_oa_processing":
            submissions.append(("eac", args["work_order_id"]))
            status = eac.setdefault(
                identity,
                {
                    "invocation_id": "e" * 48,
                    "status": "PENDING_APPROVAL",
                },
            )
        elif params["name"] == "get_oa_processing_timeline":
            assert identity in eac
            status = {"work_order_id": args["work_order_id"], "events": events}
        else:
            assert params["name"] == "get_oa_processing_status"
            status = eac[identity]
        return _result(call, status)

    def application(order, **changes):
        return {
            "order_id": order,
            "expected_version": 3,
            "action": "COMPLETE",
            "comment": "Completed work",
            "request_key": str(uuid4()),
            **changes,
        }

    applied = application("PLAT-42")
    ambiguous = application("PLAT-43")
    withdrawn = application("PLAT-44")
    eac_applied = application("PLAT-45")
    _settings(config, initial, use_eac=False)
    transport = httpx.MockTransport(gateway)
    with _client(tmp_path, enterprise_transport=transport) as hub:
        admin = _headers(_register(hub, "admin"))
        owner, token = _create_user(hub, "alice")
        alice = _headers(token)
        bob = _headers(_create_user(hub, "bob")[1])
        for item in (applied, ambiguous, withdrawn):
            assert (
                hub.post(OA, json=item, headers=alice)
                .raise_for_status()
                .json()["state"]
                == "PENDING"
            )
    receipt_id = str(uuid4())
    legacy[applied["request_key"]]["status"].update(
        state="SUCCEEDED",
        receipt={
            "asset_id": applied["order_id"],
            "status": "COMPLETED",
            "version": 4,
            "outcome": "APPLIED",
            "receipt_id": receipt_id,
        },
    )
    legacy[ambiguous["request_key"]]["status"].update(state="UNKNOWN")
    legacy[withdrawn["request_key"]]["status"].update(state="WITHDRAWN")
    with sqlite3.connect(tmp_path / "control.db") as db:
        db.execute("DROP TABLE hub_gateway_archive")

    _settings(config, initial, use_eac=True, legacy_offline=True)
    with pytest.raises(RuntimeError, match="Collect the legacy oa archive"):
        _client(tmp_path, enterprise_transport=transport)
    _settings(config, initial, use_eac=True)
    with _client(tmp_path, enterprise_transport=transport) as hub:
        assert _policy(
            hub, initial, owner.user_id, oa_execution_endpoint=f"{EAC}/oa"
        )
        key = applied["request_key"]
        archived = {"gateway": "legacy"}
        assert (
            hub.get("/api/hub/enterprise", headers=alice).json()[
                "oa_history_gateway"
            ]
            == "legacy"
        )
        assert (
            len(
                hub.get(OA, params=archived, headers=alice)
                .raise_for_status()
                .json()["items"]
            )
            == 3
        )
        assert hub.get(OA, params=archived, headers=bob).json()["items"] == []
        for suffix in ("", "/metadata", "/timeline", "/status-receipt"):
            assert (
                hub.get(
                    f"{OA}/{key}{suffix}", params=archived, headers=bob
                ).status_code
                == 404
            )
        assert hub.get(f"{OA}/{key}", headers=alice).status_code == 404
        states = (
            hub.post(
                f"{OA}/statuses",
                params=archived,
                headers=alice,
                json={"request_keys": [key]},
            )
            .raise_for_status()
            .json()["items"]
        )
        assert states == [{"request_key": key, "state": "SUCCEEDED"}]
        receipt = (
            hub.get(
                f"{OA}/{key}/status-receipt",
                params={**archived, "include_timeline": True},
                headers=alice,
            )
            .raise_for_status()
            .json()
        )
        assert (
            receipt["approval_id"],
            receipt["receipt_outcome"],
            receipt["gateway"],
        ) == (
            legacy[key]["status"]["id"],
            "APPLIED",
            "legacy",
        )
        assert receipt["events"] == events
        for action in (
            "resume",
            "resubmit",
            "withdraw",
            "request-reconciliation",
        ):
            assert (
                hub.post(
                    f"{OA}/{key}/{action}", params=archived, headers=alice
                ).status_code
                == 403
            )
        for item in (applied, application("PLAT-42"), application("PLAT-43")):
            assert hub.post(OA, json=item, headers=alice).status_code == 409
        assert len(submissions) == 3
        for item in (application("PLAT-44"), eac_applied):
            assert (
                hub.post(OA, json=item, headers=alice)
                .raise_for_status()
                .json()["state"]
                == "PENDING"
            )
        next(
            row for ident, row in eac.items() if ident[1] == "PLAT-45"
        ).update(
            status="SUCCESS",
            receipt_id=27,
        )
        assert (
            hub.post(f"{ARCHIVE}/oa/collect", headers=alice).status_code == 403
        )
        for timeline_available in (True, False):
            collected = (
                hub.post(f"{ARCHIVE}/oa/collect", headers=admin)
                .raise_for_status()
                .json()
            )
            assert collected == {"processed": 3, "next_cursor": None}
        inventory = (
            hub.get(f"{ARCHIVE}/oa", headers=admin).raise_for_status().json()
        )
        assert (
            inventory["captured"],
            inventory["sealed"],
            inventory["pending_review"],
        ) == (3, 0, 1)
        unresolved = next(
            row
            for row in inventory["items"]
            if row["request_key"] == ambiguous["request_key"]
        )
        review_path = f"{ARCHIVE}/oa/{unresolved['sequence']}/reconcile"
        review = {
            "outcome": "NOT_APPLIED",
            "evidence_reference": "OA-audit-203",
        }
        assert (
            hub.post(review_path, headers=admin, json=review).status_code
            == 409
        )

    _settings(config, initial, use_eac=True, legacy_offline=True)
    offline = True
    with _client(tmp_path, enterprise_transport=transport) as hub:
        original = (
            hub.get(
                f"{OA}/{applied['request_key']}/status-receipt",
                params={**archived, "include_timeline": True},
                headers=alice,
            )
            .raise_for_status()
            .json()
        )
        assert (
            original["receipt_id"],
            original["original_state"],
            original["events"],
        ) == (
            receipt_id,
            "SUCCEEDED",
            events,
        )
        assert original["archived_at"]
        assert (
            hub.get(
                f"{OA}/{applied['request_key']}/status-receipt",
                params=archived,
                headers=bob,
            ).status_code
            == 404
        )
        unknown_path = f"{OA}/{ambiguous['request_key']}"
        assert (
            hub.get(unknown_path, params=archived, headers=alice).json()[
                "state"
            ]
            == "UNKNOWN"
        )
        assert (
            hub.post(review_path, json=review, headers=bob).status_code == 403
        )
        first = (
            hub.post(review_path, json=review, headers=admin)
            .raise_for_status()
            .json()
        )
        assert (
            hub.post(review_path, json=review, headers=admin)
            .raise_for_status()
            .json()
            == first
        )
        assert (
            hub.post(
                review_path,
                headers=admin,
                json={**review, "outcome": "APPLIED"},
            ).status_code
            == 409
        )
        checked = (
            hub.get(unknown_path, params=archived, headers=alice)
            .raise_for_status()
            .json()
        )
        assert (
            checked["state"],
            checked["reconciliation"],
            checked["reviewed_at"],
        ) == (
            "RECONCILED",
            "NOT_APPLIED",
            first["reviewed_at"],
        )
        assert (
            hub.post(
                OA, json=application("PLAT-43"), headers=alice
            ).status_code
            == 409
        )
    assert unavailable_calls == []

    _settings(config, initial, use_eac=False)
    offline = False
    with _client(tmp_path, enterprise_transport=transport) as hub:
        assert not _policy(
            hub, initial, owner.user_id, oa_execution_endpoint=f"{EAC}/oa"
        )
        key = eac_applied["request_key"]
        receipt = (
            hub.get(
                f"{OA}/{key}/status-receipt",
                params={"gateway": "eac", "include_timeline": True},
                headers=alice,
            )
            .raise_for_status()
            .json()
        )
        assert (
            receipt["gateway"],
            receipt["state"],
            receipt["receipt_id"],
        ) == ("eac", "SUCCEEDED", 27)
        assert (
            hub.get(
                f"{OA}/{key}", params={"gateway": "eac"}, headers=bob
            ).status_code
            == 404
        )
        assert (
            hub.post(
                OA, json=application("PLAT-45"), headers=alice
            ).status_code
            == 409
        )
        assert hub.get(f"{OA}/{applied['request_key']}", headers=alice).json()[
            "archived_at"
        ]
        assert (
            hub.post(
                f"{OA}/{ambiguous['request_key']}/resume", headers=alice
            ).status_code
            == 409
        )
        assert (
            hub.post(
                OA, json=application("PLAT-43"), headers=alice
            ).status_code
            == 409
        )
        new_legacy_request = application("PLAT-51")
        assert (
            hub.post(OA, json=new_legacy_request, headers=alice)
            .raise_for_status()
            .json()["state"]
            == "PENDING"
        )
        assert (
            hub.post(
                "/api/hub/enterprise/oa/work-orders/PLAT-45/decisions",
                json={
                    k: v
                    for k, v in application("PLAT-45").items()
                    if k != "order_id"
                },
                headers=alice,
            ).status_code
            == 409
        )
    assert submissions == [
        ("legacy", applied["request_key"]),
        ("legacy", ambiguous["request_key"]),
        ("legacy", withdrawn["request_key"]),
        ("eac", "PLAT-44"),
        ("eac", "PLAT-45"),
        ("legacy", new_legacy_request["request_key"]),
    ]


class CutoverGitLab(SimulatedGateway):
    def __init__(self):
        super().__init__()
        self.lost_key = str(uuid4())
        self.legacy_submits = []
        self.eac_submits = []
        self.eac_reads = []
        self.eac_success = False
        self.wrong_commit = True
        self.pipeline_finished = False
        self.offline = False
        self.offline_calls = []

    def request(self, request):
        call = json.loads(request.content)
        params = call["params"]
        if request.url.path == "/mcp/acme/gitlab/modern":
            if self.offline:
                self.offline_calls.append(call["method"])
                return httpx.Response(503)
            if call["method"].endswith("/submit"):
                key = params["arguments"]["request_key"]
                self.legacy_submits.append(key)
                if key == self.lost_key:
                    return httpx.Response(503)
            if call["method"] == "resources/read" and params["uri"].endswith(
                self.lost_key
            ):
                return httpx.Response(404)
            return super().request(request)

        assert call["method"] == "tools/call"
        args, tool = params["arguments"], params["name"]
        claims = _claims(request)
        assert claims["aud"] == str(request.url) and request.headers["DPoP"]
        assert claims["qwenpaw_delivery_run"] == args["run_id"]
        if tool == "get_gitlab_test_pipeline":
            assert request.url.path == "/mcp/qwenpaw/gitlab-test"
            assert (
                claims["qwenpaw_delivery_observe"]
                and claims["qwenpaw_legacy_pipeline"] == "300"
            )
            self.eac_reads.append(args["run_id"])
            data = {
                **self.pipelines["300"]["receipt"],
                "state": "running",
                "unit_state": "running",
                "deploy_state": "created",
                "environment": "test",
                "reason": "",
                "artifacts": [],
            }
            if self.pipeline_finished:
                data.update(
                    state="success",
                    unit_state="success",
                    deploy_state="success",
                )
            if self.wrong_commit:
                data["commit"] = "d" * 40
        else:
            assert request.url.path == "/mcp/qwenpaw/gitlab-change"
            approval = {
                "invocation_id": "a" * 48,
                "status": "PENDING_APPROVAL",
            }
            if tool == "commit_gitlab_test_change":
                assert not claims.get("qwenpaw_delivery_observe")
                self.eac_submits.append(args["run_id"])
                data = approval
            else:
                assert (
                    tool == "get_gitlab_change_approval"
                    and claims["qwenpaw_delivery_observe"]
                )
                assert args["run_id"] in self.eac_submits
                data = (
                    approval
                    if not self.eac_success
                    else {
                        **approval,
                        "status": "SUCCESS",
                        "receipt_id": 3,
                        "change_receipt": {
                            "asset_id": args["asset_id"],
                            "branch": "qwenpaw-test/" + args["run_id"],
                            "commit": COMMIT,
                        },
                    }
                )
        return _result(call, data)


def test_gitlab_handoff_pipeline_and_ambiguous_submit_survive_rollback(
    tmp_path, configuration, monkeypatch
):
    monkeypatch.setattr(delivery_execution, "_POLL_SECONDS", 1)
    monkeypatch.setattr(delivery_execution, "_LEASE_SECONDS", 5)
    config, initial = configuration
    mock = CutoverGitLab()
    transport = httpx.MockTransport(mock.request)
    _settings(config, initial, use_eac=False)

    with _client(tmp_path, enterprise_transport=transport) as hub:
        admin = _headers(_register(hub, "admin"))
        dev, dev_token = _create_user(hub, "dev")
        lead, lead_token = _create_user(hub, "lead")
        actor, leader = _headers(dev_token), _headers(lead_token)
        outsider = _headers(_create_user(hub, "outsider")[1])
        project, _ = _project(
            hub, admin, dev, lead, resources={"gitlab": ["101"]}
        )
        pid = project["id"]
        team = f"{ADMIN}/{pid}/delivery/team"
        revision = (
            hub.get(team, headers=admin).raise_for_status().json()["revision"]
        )
        hub.put(
            team,
            headers=admin,
            json={
                "revision": revision,
                "members": [
                    {"user_id": dev.user_id, "roles": ["engineering", "qa"]},
                    {"user_id": lead.user_id, "roles": ["leader"]},
                ],
            },
        ).raise_for_status()
        base = f"{EMPLOYEE}/{pid}/delivery/work"
        work = (
            hub.post(
                base,
                headers=leader,
                json={
                    "kind": "delivery",
                    "title": "Test switch",
                    "brief": "Rates",
                    "repository": "acme/pricing",
                    "target": "production",
                },
            )
            .raise_for_status()
            .json()
        )
        path = f"{base}/{work['work_id']}/group/test-runs"
        hub.app.state.model_gateway.transport = httpx.MockTransport(
            lambda _: _answer(
                {
                    "line": 3,
                    "line_count": 2,
                    "replacement": "DEFAULT_RATE = 2\nSURCHARGE = 1",
                }
            )
        )
        original_id, verify_id, handoff_id = (uuid4().hex for _ in range(3))
        unknown_id = UUID(mock.lost_key).hex
        change = {
            "mode": "change",
            "asset_id": "101",
            "file_path": FILE,
            "first_line": 3,
            "instruction": "Update the defaults",
            "request_id": original_id,
        }
        hub.post(path, json=change, headers=actor).raise_for_status()
        _wait(hub, path, actor, original_id, "approval")
        mock.approve(original_id)
        original = _wait(hub, path, actor, original_id, "succeeded")
        verify = {
            "mode": "verify",
            "asset_id": "101",
            "source_run": original_id,
            "instruction": "Deploy the test branch",
            "request_id": verify_id,
        }
        for body in (
            verify,
            {**change, "request_id": handoff_id},
            {**verify, "request_id": unknown_id},
        ):
            hub.post(path, json=body, headers=actor).raise_for_status()
        _wait(hub, path, actor, verify_id, "approval")
        _wait(hub, path, actor, handoff_id, "approval")
        _wait_for_reason(hub, path, actor, unknown_id, "gateway_unavailable")

    # Older Hub rows lack an origin and an intent marker when a response is lost.
    with sqlite3.connect(tmp_path / "control.db") as db:
        assert (
            db.execute(
                "UPDATE hub_delivery_test_runs SET legacy_endpoint = NULL, "
                "submit_started = NULL WHERE run_id = ? AND state = 'submit'",
                (unknown_id,),
            ).rowcount
            == 1
        )

    # The original gateway records its dispatch receipt after the Hub stops.
    receipt = {
        "asset_id": "101",
        "branch": original["evidence"]["branch"],
        "commit": COMMIT,
        "pipeline_id": "300",
    }
    mock.pipelines["300"] = {"receipt": receipt, "states": ["success"]}
    mock.approvals[str(UUID(verify_id))]["status"].update(
        state="SUCCEEDED", receipt=receipt
    )
    mock.writes.append("start_gitlab_test_pipeline")
    mock.approve(handoff_id)
    original_submissions = mock.legacy_submits.copy()
    _settings(config, initial, use_eac=True)

    with _client(tmp_path, enterprise_transport=transport) as hub:
        versions = _wait_for_reason(
            hub, path, actor, verify_id, "invalid_gateway_receipt"
        )
        assert versions["evidence"]["pipeline_id"] == "300"
        assert (
            hub.post(
                path, json={**verify, "request_id": uuid4().hex}, headers=actor
            ).status_code
            == 409
        )
        assert (
            hub.post(
                f"{path}/{verify_id}/reconcile", headers=leader
            ).status_code
            == 404
        )
        mock.wrong_commit = False
        assert hub.post(f"{path}/{verify_id}/reconcile", headers=actor).json()[
            "observe_only"
        ]

        unknown = _wait_for_reason(
            hub, path, actor, unknown_id, "origin_unavailable"
        )
        assert unknown["observe_only"]
        assert (
            hub.post(f"{path}/{unknown_id}/migrate", headers=actor).status_code
            == 409
        )
        handoff = _wait_for_reason(
            hub, path, actor, handoff_id, "gateway_observing"
        )
        assert handoff["evidence"]["approval_state"] == "APPROVED"
        assert (
            hub.post(f"{path}/{handoff_id}/migrate", headers=actor).status_code
            == 409
        )
        status = mock.approvals[str(UUID(handoff_id))]["status"]
        status.update(state="RECONCILED", reconciliation="APPLIED")
        _wait_for_reason(
            hub, path, actor, handoff_id, "approval_receipt_missing"
        )
        status["reconciliation"] = "NOT_APPLIED"
        released = _wait_for_reason(
            hub, path, actor, handoff_id, "gateway_handoff_ready"
        )
        assert released["can_migrate"]
        for _ in range(2):
            migrated = (
                hub.post(f"{path}/{handoff_id}/migrate", headers=actor)
                .raise_for_status()
                .json()
            )
            assert migrated["run_id"] == handoff_id
            assert migrated["prior_approval_id"] == status["id"]
        assert (
            _wait(hub, path, actor, handoff_id, "approval")["approval_gateway"]
            == "eac"
        )
        policy = {
            "delivery_run": handoff_id,
            "gitlab_project": "101",
            "gitlab_change": True,
            "gitlab_endpoint": f"{EAC}/gitlab-change",
        }
        assert _policy(hub, initial, dev.user_id, **policy)
        assert (
            hub.post(f"{ARCHIVE}/gitlab/collect", headers=admin)
            .raise_for_status()
            .json()["processed"]
            == 4
        )
        inventory = (
            hub.get(f"{ARCHIVE}/gitlab", headers=admin)
            .raise_for_status()
            .json()
        )
        assert (
            inventory["captured"],
            inventory["sealed"],
            inventory["pending_review"],
        ) == (4, 0, 1)
        manual = next(
            item
            for item in inventory["items"]
            if item["request_key"] == unknown_id
        )
        review_path = f"{ARCHIVE}/gitlab/{manual['sequence']}/reconcile"

    _settings(config, initial, use_eac=True, legacy_offline=True)
    mock.offline = True
    with _client(tmp_path, enterprise_transport=transport) as hub:
        mock.pipeline_finished = True
        pipeline = _wait(hub, path, actor, verify_id, "succeeded")
        assert pipeline["evidence"]["monitor_gateway"] == "eac"
        read = (
            hub.get(f"{path}/{verify_id}/receipt", headers=actor)
            .raise_for_status()
            .json()
        )
        assert read["legacy_archive"]["receipt"]["pipeline_id"] == "300"
        assert hub.get(
            f"{path}/{verify_id}/receipt", headers=outsider
        ).status_code in (403, 404)
        _wait_for_reason(
            hub, path, actor, unknown_id, "legacy_reconciliation_required"
        )
        review = {
            "outcome": "APPLIED",
            "evidence_reference": "GitLab-incident-192",
        }
        assert (
            hub.post(review_path, headers=actor, json=review).status_code
            == 403
        )
        hub.post(review_path, headers=admin, json=review).raise_for_status()
        checked = (
            hub.get(f"{path}/{unknown_id}/receipt", headers=actor)
            .raise_for_status()
            .json()
        )
        assert checked["state"] == "blocked"
        assert checked["legacy_archive"]["outcome"] == "APPLIED"
        assert checked["legacy_archive"]["receipt"] is None
        assert (
            hub.post(f"{path}/{unknown_id}/migrate", headers=actor).status_code
            == 409
        )
        assert (
            hub.post(
                path, json={**verify, "request_id": uuid4().hex}, headers=actor
            ).status_code
            == 409
        )
    assert mock.offline_calls == []

    _settings(config, initial, use_eac=False)
    mock.offline = False
    with _client(tmp_path, enterprise_transport=transport) as hub:
        assert not _policy(hub, initial, dev.user_id, **policy)
        assert _policy(
            hub, initial, dev.user_id, **policy, gitlab_observe=True
        )
        mock.eac_success = True
        eac_finished = _wait(hub, path, actor, handoff_id, "succeeded")
        assert eac_finished["observe_only"]
        assert eac_finished["evidence"]["commit"] == COMMIT
        pipeline = _wait(hub, path, actor, verify_id, "succeeded")
        assert pipeline["evidence"]["pipeline_id"] == "300"
        assert pipeline["evidence"]["monitor_gateway"] == "eac"
        _wait_for_reason(hub, path, actor, unknown_id, "legacy_reconciled")
        assert (
            hub.post(
                path, json={**verify, "request_id": uuid4().hex}, headers=actor
            ).status_code
            == 409
        )
    assert mock.eac_reads and set(mock.eac_reads) == {verify_id}
    assert mock.eac_submits == [handoff_id]
    assert mock.lost_key in original_submissions
    assert mock.legacy_submits == original_submissions
    assert mock.writes == [
        "commit_gitlab_test_change",
        "start_gitlab_test_pipeline",
    ]


def _wait_for_reason(hub, path, headers, run_id, reason):
    deadline = monotonic() + 15
    while monotonic() < deadline:
        entries = (
            hub.get(path, headers=headers).raise_for_status().json()["items"]
        )
        run = next(item for item in entries if item["run_id"] == run_id)
        if run["reason"] == reason:
            return run
        sleep(0.05)
    raise AssertionError(run)
