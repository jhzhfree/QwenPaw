"""Task group test delivery with a simulated GitLab and approval ledger."""

import json
from time import monotonic, sleep
from uuid import UUID, uuid4

import httpx
import jwt

from qwenpaw.hub import delivery_execution
from tests.unit.hub.test_control_app import _client, _create_user, _headers, _register
from tests.unit.hub.test_delivery_subtasks import _answer
from tests.unit.hub.test_delivery_workbench import _assign, _change, _finish
from tests.unit.hub.test_enterprise_projects import (
    ADMIN,
    EMPLOYEE,
    _project,
    configuration as configuration,
)

REPOSITORY = "acme/pricing"
FILE = "src/pricing.py"
COMMIT = "c" * 40


class SimulatedGateway:
    def __init__(self):
        self.approvals = {}
        self.writes = []
        self.users = {}
        self.pipeline_states = ["running", "success", "failed"]
        self.pipelines = {}

    def request(self, request):
        token = request.headers["Authorization"].split()[1]
        claims = jwt.decode(token, options={"verify_signature": False})
        actor = claims["sub"]
        body = json.loads(request.content)
        method, params = body["method"], body["params"]
        assert claims["aud"] == str(request.url)
        if request.url.path == "/mcp/qwenpaw/gitlab":
            assert claims["qwenpaw_instance_id"] == "workspace-test"
            assert method == "tools/call" and params["name"] == "get_gitlab_project"
            assert params["arguments"] == {"asset_id": "101"}
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {
                        "isError": False,
                        "structuredContent": {
                            "asset_id": "101",
                            "name": "Pricing",
                            "path": "acme/migrated-pricing",
                            "default_branch": "main",
                            "archived": False,
                        },
                    },
                },
            )
        assert request.url.path == "/mcp/acme/gitlab/modern"
        assert "qwenpaw_instance_id" not in claims
        if method == "resources/read":
            key = params["uri"].split("=")[1]
            entry = self.approvals[key]
            assert actor == entry["actor"]
            result = {
                "contents": [
                    {"uri": params["uri"], "text": json.dumps(entry["status"])}
                ]
            }
        else:
            name, args = params["name"], params["arguments"]
            assert args["asset_id"] == "101"
            self.users[name] = actor
            if method.endswith("/submit"):
                key = args["request_key"]
                entry = self.approvals.setdefault(
                    key,
                    {
                        "actor": actor,
                        "args": args,
                        "status": {
                            "id": str(uuid4()),
                            "asset": "101",
                            "tool": name,
                            "state": "PENDING",
                        },
                    },
                )
                assert entry["args"] == args and entry["actor"] == actor
                data = entry["status"]
            elif name == "get_gitlab_project":
                data = {
                    "asset_id": "101",
                    "name": "Pricing",
                    "path": REPOSITORY,
                    "default_branch": "main",
                    "archived": False,
                }
            elif name == "read_gitlab_delivery_source":
                assert args == {"asset_id": "101", "path": FILE, "first": 3}
                data = {
                    "asset_id": "101",
                    "path": FILE,
                    "base_sha": "a" * 40,
                    "file_sha": "b" * 40,
                    "lines": [
                        {"number": 3, "text": "DEFAULT_RATE = 1"},
                        {"number": 4, "text": "SURCHARGE = 0"},
                    ],
                }
            elif name == "get_gitlab_test_pipeline":
                pipeline = self.pipelines[args["pipeline_id"]]
                state = pipeline["states"][0]
                if len(pipeline["states"]) > 1:
                    pipeline["states"].pop(0)
                data = {
                    **pipeline["receipt"],
                    "state": state,
                    "unit_state": state,
                    "deploy_state": "success" if state == "success" else "created",
                    "environment": "test",
                    "reason": "script_failure" if state == "failed" else "",
                    "artifacts": [{"name": "reports.zip", "job_id": "88"}]
                    if state != "running"
                    else [],
                }
            else:
                key = args["request_key"]
                entry = self.approvals[key]
                assert (
                    entry["status"]["state"] == "APPROVED"
                    and entry["args"] == args
                    and entry["actor"] == actor
                )
                self.writes.append(name)
                if name == "commit_gitlab_test_change":
                    assert args["line"] == 3 and args["line_count"] == 2
                    assert args["replacement"] == "DEFAULT_RATE = 2\nSURCHARGE = 1"
                    self.branch = "qwenpaw-test/" + UUID(entry["status"]["id"]).hex
                    data = {"asset_id": "101", "branch": self.branch, "commit": COMMIT}
                else:
                    assert name == "start_gitlab_test_pipeline"
                    assert args["branch"] == self.branch and args["commit"] == COMMIT
                    pipeline_id = str(300 + len(self.pipelines))
                    data = {
                        "asset_id": "101",
                        "pipeline_id": pipeline_id,
                        "branch": self.branch,
                        "commit": COMMIT,
                    }
                    self.pipelines[pipeline_id] = {
                        "receipt": data,
                        "states": self.pipeline_states[:2]
                        if not self.pipelines
                        else ["failed"],
                    }
                entry["status"].update(state="SUCCEEDED", receipt=data)
                if data.get("pipeline_id") == "300":
                    # The write happened before the gateway response was lost.
                    return httpx.Response(503)
            result = {"structuredContent": data, "isError": False}
        return httpx.Response(
            200, json={"jsonrpc": "2.0", "id": body["id"], "result": result}
        )

    def approve(self, run_id):
        self.approvals[str(UUID(run_id))]["status"]["state"] = "APPROVED"


def _wait(client, path, headers, run_id, state):
    deadline = monotonic() + 10
    while monotonic() < deadline:
        entries = client.get(path, headers=headers).raise_for_status().json()["items"]
        run = next(entry for entry in entries if entry["run_id"] == run_id)
        if run["state"] == state:
            return run
        assert run["state"] not in ("succeeded", "blocked", "failed"), run
        sleep(0.04)
    raise AssertionError(run)


def test_commit_verify_failure_and_revocation_in_the_task_group(
    tmp_path, configuration, monkeypatch
):
    monkeypatch.setattr(delivery_execution, "_POLL_SECONDS", 1)
    config, settings = configuration
    config.write_text(
        json.dumps(
            {
                **settings,
                "project_delivery_enabled": True,
                "project_delivery_gitlab_execution_enabled": True,
                "gitlab_read_endpoint": "https://eac.example.test/mcp/qwenpaw/gitlab",
                "gitlab_browse_url": "https://git.example.test",
            }
        )
    )
    gateway = SimulatedGateway()
    with _client(
        tmp_path, enterprise_transport=httpx.MockTransport(gateway.request)
    ) as client:
        admin = _headers(_register(client, "directoryadmin"))
        names = {
            "lead": "leader",
            "dev": "engineering",
            "tester": "qa",
            "pm": "product",
        }
        identities = {name: _create_user(client, name) for name in names}
        headers = {name: _headers(identity[1]) for name, identity in identities.items()}
        assert (
            client.get(
                "/api/hub/enterprise/gitlab/projects/101",
                headers=headers["dev"],
            ).raise_for_status().json()["path"]
            == "acme/migrated-pricing"
        )
        project, project_input = _project(
            client,
            admin,
            *(user for user, _ in identities.values()),
            resources={"gitlab": ["101"]},
        )
        p = project["id"]
        team = f"{ADMIN}/{p}/delivery/team"

        def configure_roles(people):
            revision = (
                client.get(team, headers=admin).raise_for_status().json()["revision"]
            )
            client.put(
                team,
                headers=admin,
                json={
                    "revision": revision,
                    "members": [
                        {"user_id": identities[name][0].user_id, "roles": [role]}
                        for name, role in people.items()
                    ],
                },
            ).raise_for_status()

        configure_roles(names)
        base = f"{EMPLOYEE}/{p}/delivery"
        work = f"{base}/work"
        item_input = {
            "kind": "delivery",
            "title": "Change default rates",
            "brief": "Rates",
            "repository": REPOSITORY,
            "target": "production",
        }
        item = (
            client.post(work, headers=headers["lead"], json=item_input)
            .raise_for_status()
            .json()
        )
        group = f"{work}/{item['work_id']}"
        path = f"{group}/group/test-runs"

        def model(request):
            payload = json.loads(request.content)
            scope = json.loads(payload["messages"][1]["content"])
            assert scope["path"] == FILE and len(scope["lines"]) == 2
            assert "tools" not in payload
            return _answer(
                {
                    "line": 3,
                    "line_count": 2,
                    "replacement": "DEFAULT_RATE = 2\nSURCHARGE = 1",
                }
            )

        client.app.state.model_gateway.transport = httpx.MockTransport(model)
        change = {
            "mode": "change",
            "asset_id": "101",
            "file_path": FILE,
            "first_line": 3,
            "instruction": "Update the defaults",
            "request_id": uuid4().hex,
        }
        assert (
            client.post(path, headers=headers["tester"], json=change).status_code == 403
        )
        assert (
            client.post(
                path, headers=headers["dev"], json={**change, "asset_id": "202"}
            ).status_code
            == 403
        )
        assert (
            client.post(
                path,
                headers=headers["dev"],
                json={**change, "file_path": ".gitlab-ci.yml"},
            ).status_code
            == 422
        )
        for _ in range(2):
            assert (
                client.post(path, headers=headers["dev"], json=change).status_code
                == 202
            )
        change_id = change["request_id"]
        draft = _wait(client, path, headers["lead"], change_id, "approval")
        assert draft["evidence"] == {"approval_state": "PENDING"}
        assert gateway.writes == []
        gateway.approve(change_id)
        commit = _wait(client, path, headers["lead"], change_id, "succeeded")
        assert commit["evidence"]["commit"] == COMMIT

        verify = {
            "mode": "verify",
            "asset_id": "101",
            "source_run": change_id,
            "instruction": "Verify the test deployment",
            "request_id": uuid4().hex,
        }
        other = (
            client.post(work, headers=headers["lead"], json=item_input)
            .raise_for_status()
            .json()
        )
        other_path = f"{work}/{other['work_id']}/group/test-runs"
        assert (
            client.post(other_path, headers=headers["tester"], json=verify).status_code
            == 409
        )
        assert client.post(path, headers=headers["dev"], json=verify).status_code == 403
        assert (
            client.post(path, headers=headers["tester"], json=verify).status_code == 202
        )
        _wait(client, path, headers["lead"], verify["request_id"], "approval")
        assert len(gateway.writes) == 1
        gateway.approve(verify["request_id"])
        verified = _wait(
            client, path, headers["lead"], verify["request_id"], "succeeded"
        )
        assert (
            verified["evidence"]["unit_state"]
            == verified["evidence"]["deploy_state"]
            == "success"
        )
        assert verified["evidence"]["artifacts"] == [
            {
                "name": "reports.zip",
                "job_id": "88",
                "url": "https://git.example.test/acme/pricing/-/jobs/88/artifacts/download",
            }
        ]
        assert (
            gateway.users["commit_gitlab_test_change"]
            != gateway.users["start_gitlab_test_pipeline"]
        )

        retry_id = uuid4().hex
        client.post(
            path, headers=headers["tester"], json={**verify, "request_id": retry_id}
        ).raise_for_status()
        _wait(client, path, headers["lead"], retry_id, "approval")
        gateway.approve(retry_id)
        failure = _wait(client, path, headers["pm"], retry_id, "failed")
        assert failure["reason"] == "script_failure"
        assert failure["evidence"]["deploy_state"] == "created"
        events = (
            client.get(f"{group}/events", headers=headers["pm"])
            .raise_for_status()
            .json()["items"]
        )
        assert any(
            event["kind"] == "test_run" and event["detail"]["test_run"] == failure
            for event in events
        )
        assert any(
            event["detail"].get("test_run", {}).get("state") == "pipeline"
            for event in events
        )

        revoked_id = uuid4().hex
        client.post(
            path, headers=headers["tester"], json={**verify, "request_id": revoked_id}
        ).raise_for_status()
        _wait(client, path, headers["lead"], revoked_id, "approval")
        configure_roles(
            {name: role for name, role in names.items() if name != "tester"}
        )
        gateway.approve(revoked_id)
        assert (
            _wait(client, path, headers["lead"], revoked_id, "blocked")["reason"]
            == "access_changed"
        )
        assert gateway.writes == [
            "commit_gitlab_test_change",
            "start_gitlab_test_pipeline",
            "start_gitlab_test_pipeline",
        ]
        untouched = client.get(group, headers=headers["lead"]).raise_for_status().json()
        assert untouched["revision"] == item["revision"]
        assert not any(stage["state"] == "done" for stage in untouched["stages"])

        def claim(work_item, stage, owner):
            return _assign(
                client, base, work_item, stage, headers["lead"], identities[owner][0]
            )

        def attach(work_item, stage, run_id, *, status=200, who="dev", **fields):
            return _change(
                client,
                base,
                work_item,
                stage,
                "complete",
                headers[who],
                expect=status,
                gitlab_run_id=run_id,
                result={"summary": "Verified GitLab delivery", **fields},
            )

        def prepare_implementation(work_item):
            work_item = claim(work_item, "requirements", "pm")
            work_item = _change(
                client, base, work_item, "requirements", "start", headers["pm"]
            )
            attach(work_item, "requirements", change_id, status=422, who="pm")
            work_item = _change(
                client,
                base,
                work_item,
                "requirements",
                "complete",
                headers["pm"],
                result={"summary": "Requirement accepted"},
            )
            work_item = claim(work_item, "implementation", "dev")
            return _change(
                client, base, work_item, "implementation", "start", headers["dev"]
            )

        other = prepare_implementation(other)
        attach(other, "implementation", change_id, status=409)
        item = prepare_implementation(item)
        attach(item, "implementation", change_id, status=403, who="lead")
        attach(item, "implementation", change_id, status=422, commit="f" * 40)
        attach(item, "implementation", verified["run_id"], status=409)
        item = attach(item, "implementation", change_id)
        stages = {stage["key"]: stage for stage in item["stages"]}
        assert stages["implementation"]["result"]["commit"] == COMMIT
        assert (
            stages["implementation"]["result"]["gitlab"]["approval_id"]
            == commit["approval_id"]
        )
        assert stages["unit_tests"]["gitlab_evidence_mode"] == "verify"

        item = claim(item, "unit_tests", "dev")
        item = _change(client, base, item, "unit_tests", "start", headers["dev"])
        attach(item, "unit_tests", failure["run_id"], status=409)
        attach(item, "unit_tests", change_id, status=409)
        item = attach(item, "unit_tests", verified["run_id"])
        item = claim(item, "test_environment", "dev")
        item = _change(client, base, item, "test_environment", "start", headers["dev"])
        removed = (
            client.put(
                f"{ADMIN}/{p}",
                headers=admin,
                json={
                    **project_input,
                    "revision": project["revision"],
                    "resources": {},
                },
            )
            .raise_for_status()
            .json()
        )
        attach(item, "test_environment", verified["run_id"], status=403)
        restored_project = (
            client.put(
                f"{ADMIN}/{p}",
                headers=admin,
                json={**project_input, "revision": removed["revision"]},
            )
            .raise_for_status()
            .json()
        )
        item = attach(item, "test_environment", verified["run_id"])
        stages = {stage["key"]: stage for stage in item["stages"]}
        assert stages["test_environment"]["result"]["target"] == "test"
        assert stages["test_environment"]["result"]["gitlab"]["pipeline_id"] == "300"
        assert (
            stages["baseline"]["state"]
            == stages["release_approval"]["state"]
            == "waiting"
        )
        pipeline_url = "https://git.example.test/acme/pricing/-/pipelines/300"
        assert item["release"]["unit_tests_reference"] == pipeline_url
        assert item["release"]["test_deployment_reference"] == pipeline_url
        events = (
            client.get(f"{group}/events", headers=headers["lead"])
            .raise_for_status()
            .json()["items"]
        )
        assert any(
            event["kind"] == "complete"
            and event["stage_key"] == "test_environment"
            and event["detail"]["gitlab"]["run_id"] == verified["run_id"]
            for event in events
        )

        configure_roles(names)
        for stage, owner, fields in (
            ("test_cases", "tester", {"reference": "qa-cases-1"}),
            ("baseline", "tester", {"reference": "qa-baseline-1", "commit": COMMIT}),
            ("test_report", "tester", {"reference": "qa-report-1", "commit": COMMIT}),
            (
                "package",
                "dev",
                {"reference": "artifact-1", "commit": COMMIT, "sha256": "a" * 64},
            ),
            ("backup", "dev", {"reference": "backup-1", "target": "production"}),
        ):
            item = claim(item, stage, owner)
            item = _finish(client, base, item, stage, headers[owner], **fields)
        item = claim(item, "production", "dev")
        item = claim(item, "release_approval", "lead")
        item = _change(client, base, item, "release_approval", "start", headers["lead"])
        removed = (
            client.put(
                f"{ADMIN}/{p}",
                headers=admin,
                json={
                    **project_input,
                    "revision": restored_project["revision"],
                    "resources": {},
                },
            )
            .raise_for_status()
            .json()
        )
        _change(
            client,
            base,
            item,
            "release_approval",
            "complete",
            headers["lead"],
            expect=403,
            result={"summary": "Approve these exact receipts"},
        )
        client.put(
            f"{ADMIN}/{p}",
            headers=admin,
            json={**project_input, "revision": removed["revision"]},
        ).raise_for_status()
        item = _change(
            client,
            base,
            item,
            "release_approval",
            "complete",
            headers["lead"],
            result={"summary": "Approve these exact receipts"},
        )
        approval = next(
            stage for stage in item["stages"] if stage["key"] == "release_approval"
        )
        assert (
            approval["result"]["release"]["test_deployment_reference"] == pipeline_url
        )

        item = _change(
            client,
            base,
            item,
            "implementation",
            "rework",
            headers["lead"],
            result={"summary": "Reimplement with a newer commit"},
        )
        assert "unit_tests_reference" not in item["release"]
        item = _finish(
            client, base, item, "implementation", headers["dev"], commit="f" * 40
        )
        item = _change(client, base, item, "unit_tests", "start", headers["dev"])
        attach(item, "unit_tests", verified["run_id"], status=409)
