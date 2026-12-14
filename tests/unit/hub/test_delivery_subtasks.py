"""Exercise chat delegation through the real durable queue and model gateway."""

import asyncio
import json
from threading import Event
from time import monotonic, sleep
from uuid import uuid4

import httpx

from qwenpaw.hub.database import connect_hub_database
from tests.unit.hub.test_delivery_workbench import collaboration as collaboration
from tests.unit.hub.test_enterprise_projects import configuration as configuration


def _group(client, base, headers):
    task = (
        client.post(
            f"{base}/work",
            headers=headers,
            json={
                "kind": "coordination",
                "title": "Supplier handoff",
                "brief": "Prepare supplier validation",
            },
        )
        .raise_for_status()
        .json()
    )
    return f"{base}/work/{task['work_id']}", task


def _wait(client, path, headers, count):
    until = monotonic() + 12
    while monotonic() < until:
        rows = (
            client.get(f"{path}/group/subtasks", headers=headers)
            .raise_for_status()
            .json()["items"]
        )
        if len(rows) == count and all(
            row["state"] in ("delivered", "blocked") for row in rows
        ):
            return rows
        sleep(0.05)
    raise AssertionError(rows)


def _answer(result):
    return httpx.Response(
        200,
        json={
            "id": "response",
            "object": "chat.completion",
            "model": "fixture",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": json.dumps(result)},
                }
            ],
            "usage": {"prompt_tokens": 21, "completion_tokens": 33, "total_tokens": 54},
        },
    )


def test_leader_dispatch_and_role_mention_run_with_the_requesters_budget(
    tmp_path, collaboration
):
    client, _, users, headers, _, _, _, base, _, _ = collaboration
    url, task = _group(client, base, headers["lead"])
    calls = []

    def upstream(request):
        body = json.loads(request.content)
        assert "tools" not in body
        prompt = body["messages"][0]["content"]
        role = next(
            role
            for word, role in (
                ("non-goals", "product"),
                ("implementation proposal", "engineering"),
                ("verification plan", "qa"),
            )
            if word in prompt
        )
        context = json.loads(body["messages"][1]["content"])
        calls.append((role, context))
        if context["request"].endswith("Check the missing fixture"):
            return _answer({"state": "blocked", "summary": "A fixture needs an owner"})
        return _answer(
            {
                "state": "delivered",
                "summary": f"{role} ready",
                "deliverable": f"Review the {role} draft",
            }
        )

    client.app.state.model_gateway.transport = httpx.MockTransport(upstream)
    order = {
        "kind": "discussion",
        "text": "Prepare a cross-role handoff",
        "delegate": True,
        "request_id": uuid4().hex,
    }
    assert (
        client.post(f"{url}/messages", json=order, headers=headers["qa"]).status_code
        == 403
    )
    for _ in range(2):
        assert (
            client.post(
                f"{url}/messages", json=order, headers=headers["lead"]
            ).status_code
            == 204
        )
    rows = _wait(client, url, headers["lead"], 3)
    jobs = {row["role"]: row for row in rows}
    assert [role for role, _ in calls] == ["product", "engineering", "qa"]
    assert calls[1][1]["prior_stage_draft"]["deliverable"] == "Review the product draft"
    assert jobs["qa"]["depends_on"] == jobs["engineering"]["subtask_id"]
    assert jobs["engineering"]["depends_on"] == jobs["product"]["subtask_id"]
    assert jobs["qa"]["assignee_id"] == users["qa"].user_id
    assert jobs["product"]["assignee_id"] == users["product"].user_id
    assert {row["state"] for row in rows} == {"delivered"}
    events = (
        client.get(f"{url}/events", headers=headers["product"])
        .raise_for_status()
        .json()["items"]
    )
    assert {
        item["detail"]["subtask"]["state"]
        for item in events
        if item["kind"] == "subtask"
    } == {"queued", "running", "delivered"}
    assert any(
        item["detail"].get("deliverable") == "Review the engineering draft"
        for item in events
    )
    assert (
        client.get(url, headers=headers["lead"]).json()["revision"] == task["revision"]
    )
    assert (
        client.get(f"{url}/group/subtasks", headers=headers["outsider"]).status_code
        == 404
    )

    client.post(
        f"{url}/messages",
        headers=headers["qa"],
        json={
            "kind": "question",
            "text": "@测试智能体 Check the missing fixture",
            "request_id": uuid4().hex,
        },
    ).raise_for_status()
    rows = _wait(client, url, headers["qa"], 4)
    blocked = next(row for row in rows if row["state"] == "blocked")
    assert blocked["depends_on"] is None
    assert calls[-1][0] == "qa"
    mine = (
        client.get(f"{base}/work", headers=headers["qa"], params={"mine": True})
        .raise_for_status()
        .json()
    )
    assert [item["work_id"] for item in mine["items"]] == [task["work_id"]]
    with connect_hub_database(tmp_path / "control.db") as db:
        ledger = dict(
            db.execute(
                "SELECT user_id, COUNT(*) FROM hub_model_requests GROUP BY user_id"
            ).fetchall()
        )
    assert ledger == {users["lead"].user_id: 3, users["qa"].user_id: 1}


def test_revoke_leader_while_specialist_runs_withholds_result_and_stops_chain(
    collaboration,
):
    client, _, _, headers, _, _, _, base, update_team, roles = collaboration
    url, _ = _group(client, base, headers["lead"])
    started, release = Event(), Event()
    calls = []

    async def upstream(request):
        calls.append(request.url.path)
        started.set()
        await asyncio.to_thread(release.wait, 8)
        return _answer(
            {
                "state": "delivered",
                "summary": "A withdrawn result",
                "deliverable": "Withdrawn work",
            }
        )

    client.app.state.model_gateway.transport = httpx.MockTransport(upstream)
    client.post(
        f"{url}/messages",
        headers=headers["lead"],
        json={
            "kind": "discussion",
            "text": "Validate a release",
            "request_id": uuid4().hex,
            "delegate": True,
            "agents": ["product", "engineering"],
        },
    ).raise_for_status()
    try:
        assert started.wait(8)
        update_team({**roles, "lead": []}).raise_for_status()
    finally:
        release.set()
    rows = _wait(client, url, headers["qa"], 2)
    assert {row["role"]: row["reason"] for row in rows} == {
        "product": "access_changed",
        "engineering": "dependency",
    }
    events = (
        client.get(f"{url}/events", headers=headers["qa"])
        .raise_for_status()
        .json()["items"]
    )
    assert all(item["text"] != "A withdrawn result" for item in events)
    assert len(calls) == 1
