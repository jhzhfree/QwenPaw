"""Exercise cross-role work, independent release review and project isolation."""

import hashlib
import json
from uuid import uuid4

import pytest

from qwenpaw.hub.database import connect_hub_database
from qwenpaw.hub.maintenance import (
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
    ADMIN,
    EMPLOYEE,
    _project,
    configuration as configuration,
)

COMMIT = "a" * 40


@pytest.fixture
def collaboration(tmp_path, configuration):
    config, settings = configuration
    config.write_text(json.dumps({**settings, "project_delivery_enabled": True}))
    with _client(tmp_path) as client:
        admin = _headers(_register(client, "directoryadmin"))
        identities, headers = {}, {}
        for name in (
            "lead",
            "product",
            "engineer",
            "qa",
            "substitute",
            "outsider",
        ):
            identity, token = _create_user(client, name)
            identities[name] = identity
            headers[name] = _headers(token)
        project, policy = _project(
            client,
            admin,
            *(identities[name] for name in identities if name != "outsider"),
            name="Delivery acceptance",
        )
        separate, _ = _project(
            client, admin, identities["outsider"], name="Separate project"
        )
        p = project["id"]
        management = f"{ADMIN}/{p}/delivery/team"
        base = f"{EMPLOYEE}/{p}/delivery"
        assignments = {
            "lead": ["leader"],
            "product": ["product"],
            "engineer": ["engineering", "qa", "leader"],
            "qa": ["qa"],
            "substitute": ["leader"],
        }

        def team(roles):
            revision = (
                client.get(management, headers=admin)
                .raise_for_status()
                .json()["revision"]
            )
            return client.put(
                management,
                headers=admin,
                json={
                    "revision": revision,
                    "members": [
                        {"user_id": identities[name].user_id, "roles": values}
                        for name, values in roles.items()
                    ],
                },
            )

        team(assignments).raise_for_status()
        yield (
            client,
            admin,
            identities,
            headers,
            project,
            policy,
            separate,
            base,
            team,
            assignments,
        )


def _change(client, base, work, stage, action, headers, expect=200, **fields):
    response = client.post(
        f"{base}/work/{work['work_id']}/stages/{stage}",
        headers=headers,
        json={"action": action, "revision": work["revision"], **fields},
    )
    assert response.status_code == expect, response.text
    return response.json()


def _finish(client, base, work, stage, headers, **result):
    active = _change(client, base, work, stage, "start", headers)
    return _change(
        client,
        base,
        active,
        stage,
        "complete",
        headers,
        result={"summary": stage, **result},
    )


def _assign(client, base, work, stage, headers, employee):
    return _change(
        client, base, work, stage, "assign", headers, assignee_id=employee.user_id
    )


def test_release_work_has_current_evidence_and_independent_review(
    collaboration,
):
    (
        client,
        admin,
        people,
        h,
        project,
        policy,
        separate,
        base,
        team,
        assignments,
    ) = collaboration
    body = {
        "kind": "delivery",
        "title": "New supplier screen",
        "brief": "Build and verify the requirement",
        "repository": "acme/supplier",
        "target": "supplier-production",
        "request_id": uuid4().hex,
    }
    work = (
        client.post(f"{base}/work", headers=h["lead"], json=body)
        .raise_for_status()
        .json()
    )
    assert (
        client.post(f"{base}/work", headers=h["lead"], json=body).json()["work_id"]
        == work["work_id"]
    )
    assert (
        client.post(
            f"{base}/work",
            headers=h["lead"],
            json={**body, "brief": "Different input"},
        ).status_code
        == 409
    )
    assert (
        client.get(f"{base}/work/{work['work_id']}", headers=admin).status_code == 404
    )
    assert (
        client.get(f"{base}/work/{work['work_id']}", headers=h["outsider"]).status_code
        == 404
    )
    assert (
        client.get(
            f"{EMPLOYEE}/{separate['id']}/delivery/work/{work['work_id']}",
            headers=h["lead"],
        ).status_code
        == 404
    )
    _change(client, base, work, "unit_tests", "start", h["engineer"], expect=403)
    _change(
        client,
        base,
        work,
        "implementation",
        "assign",
        h["lead"],
        expect=422,
        assignee_id=people["product"].user_id,
    )
    assigned = _change(
        client,
        base,
        work,
        "requirements",
        "assign",
        h["lead"],
        assignee_id=people["product"].user_id,
    )
    _change(client, base, work, "requirements", "start", h["product"], expect=409)
    for stage in (
        "implementation",
        "unit_tests",
        "test_environment",
        "package",
        "backup",
        "production",
        "baseline",
        "release_approval",
    ):
        assigned = _assign(client, base, assigned, stage, h["lead"], people["engineer"])
    for stage in ("test_cases", "test_report"):
        assigned = _assign(client, base, assigned, stage, h["qa"], people["qa"])
    _change(client, base, assigned, "unit_tests", "start", h["engineer"], expect=409)
    engineer_list = (
        client.get(f"{base}/work?mine=true", headers=h["engineer"])
        .raise_for_status()
        .json()
    )
    assert [item["work_id"] for item in engineer_list["items"]] == [work["work_id"]]
    work = _finish(
        client,
        base,
        assigned,
        "requirements",
        h["product"],
        reference="REQ-33",
    )
    work = _finish(client, base, work, "test_cases", h["qa"], reference="BASELINE-33")
    work = _finish(client, base, work, "implementation", h["engineer"], commit=COMMIT)
    work = _finish(
        client,
        base,
        work,
        "unit_tests",
        h["engineer"],
        reference="UNIT-733",
        commit=COMMIT,
    )
    work = _finish(
        client,
        base,
        work,
        "test_environment",
        h["engineer"],
        reference="STAGING-736",
        commit=COMMIT,
        target="supplier-staging",
    )

    # A developer with an additional QA role has to hand off independent acceptance.
    work = _change(client, base, work, "baseline", "start", h["engineer"])
    _change(
        client,
        base,
        work,
        "baseline",
        "complete",
        h["engineer"],
        expect=403,
        result={
            "summary": "Attempted self-acceptance",
            "reference": "BASELINE-33",
            "commit": COMMIT,
        },
    )
    work = _change(
        client,
        base,
        work,
        "baseline",
        "assign",
        h["lead"],
        assignee_id=people["qa"].user_id,
    )
    work = _change(client, base, work, "baseline", "start", h["qa"])
    work = _change(
        client,
        base,
        work,
        "baseline",
        "rework",
        h["qa"],
        result={"summary": "Fix the supplier filter"},
    )
    states = {stage["key"]: stage["state"] for stage in work["stages"]}
    assert (
        states["test_cases"] == "done"
        and states["implementation"] == states["test_environment"] == "waiting"
    )
    assert any(
        event["kind"] == "rework" and "package" in event["detail"]["reset"]
        for event in client.get(
            f"{base}/work/{work['work_id']}/events", headers=h["lead"]
        )
        .raise_for_status()
        .json()["items"]
    )

    for stage, data in (
        ("implementation", {}),
        ("unit_tests", {"reference": "UNIT-734"}),
        (
            "test_environment",
            {"reference": "STAGING-737", "target": "supplier-staging"},
        ),
    ):
        work = _finish(client, base, work, stage, h["engineer"], commit=COMMIT, **data)
    work = _finish(
        client,
        base,
        work,
        "baseline",
        h["qa"],
        reference="PASS-33",
        commit=COMMIT,
    )
    work = _finish(
        client,
        base,
        work,
        "test_report",
        h["qa"],
        reference="REPORT-33",
        commit=COMMIT,
    )
    digest = hashlib.sha256(b"simulated supplier release package").hexdigest()
    work = _finish(
        client,
        base,
        work,
        "package",
        h["engineer"],
        reference="artifact:33",
        commit=COMMIT,
        sha256=digest,
    )
    work = _finish(
        client,
        base,
        work,
        "backup",
        h["engineer"],
        reference="backup:33",
        target=body["target"],
    )

    work = _change(client, base, work, "release_approval", "start", h["engineer"])
    _change(
        client,
        base,
        work,
        "release_approval",
        "complete",
        h["engineer"],
        expect=403,
        result={"summary": "Self-approval"},
    )
    work = _change(
        client,
        base,
        work,
        "release_approval",
        "assign",
        h["lead"],
        assignee_id=people["lead"].user_id,
    )
    work = _finish(client, base, work, "release_approval", h["lead"])
    work = _change(client, base, work, "production", "start", h["engineer"])
    result = {
        "summary": "Recorded simulated release",
        "reference": "ci:deploy-336",
        "commit": COMMIT,
        "sha256": digest,
        "target": body["target"],
    }
    _change(
        client,
        base,
        work,
        "production",
        "complete",
        h["engineer"],
        expect=409,
        result={**result, "sha256": "b" * 64},
    )

    team({**assignments, "lead": []}).raise_for_status()
    detail = (
        client.get(f"{base}/work/{work['work_id']}", headers=h["engineer"])
        .raise_for_status()
        .json()
    )
    assert detail["approval_needs_review"]
    assert (
        "complete"
        not in next(
            stage for stage in detail["stages"] if stage["key"] == "production"
        )["actions"]
    )
    _change(
        client,
        base,
        work,
        "production",
        "complete",
        h["engineer"],
        expect=409,
        result=result,
    )
    work = _change(
        client,
        base,
        work,
        "release_approval",
        "reopen_approval",
        h["substitute"],
        result={"summary": "Original reviewer was removed"},
    )
    work = _change(
        client,
        base,
        work,
        "release_approval",
        "assign",
        h["substitute"],
        assignee_id=people["substitute"].user_id,
    )
    work = _finish(client, base, work, "release_approval", h["substitute"])
    client.put(
        f"{ADMIN}/{project['id']}",
        headers=admin,
        json={**policy, "revision": 1, "resources": {"jira": ["SUPPLY"]}},
    ).raise_for_status()
    _change(client, base, work, "production", "start", h["engineer"], expect=409)
    work = _change(
        client,
        base,
        work,
        "release_approval",
        "reopen_approval",
        h["substitute"],
        result={"summary": "Recheck release under the updated project policy"},
    )
    work = _finish(client, base, work, "release_approval", h["substitute"])
    work = _finish(
        client,
        base,
        work,
        "production",
        h["engineer"],
        **{key: value for key, value in result.items() if key != "summary"},
    )
    listing = (
        client.get(f"{base}/work", headers=h["substitute"])
        .raise_for_status()
        .json()["items"]
    )
    assert listing[0]["done_steps"] == listing[0]["total_steps"] == 11
    assert (
        next(stage for stage in work["stages"] if stage["key"] == "production")[
            "result"
        ]["sha256"]
        == digest
    )


def test_product_planning_questions_and_project_role_regrants(collaboration):
    (
        client,
        admin,
        people,
        h,
        project,
        policy,
        separate,
        base,
        team,
        assignments,
    ) = collaboration
    body = {
        "kind": "product",
        "title": "Supplier automation market",
        "brief": "Compare ways to automate supplier reviews",
    }
    assert client.post(f"{base}/work", headers=h["qa"], json=body).status_code == 403
    initiative = (
        client.post(f"{base}/work", headers=h["product"], json=body)
        .raise_for_status()
        .json()
    )
    for stage in ("market_research", "product_plan", "product_discussion"):
        initiative = _assign(
            client, base, initiative, stage, h["product"], people["product"]
        )
    initiative = _finish(
        client,
        base,
        initiative,
        "market_research",
        h["product"],
        reference="RESEARCH-11",
    )
    initiative = _finish(client, base, initiative, "product_plan", h["product"])
    url = f"{base}/work/{initiative['work_id']}"
    client.post(
        f"{url}/messages",
        headers=h["lead"],
        json={"kind": "question", "text": "Which customer needs this first?"},
    ).raise_for_status()
    revision = client.get(f"{url}/events", headers=h["lead"]).json()["items"][0][
        "revision"
    ]
    client.post(
        f"{url}/messages",
        headers=h["product"],
        json={"kind": "reply", "reply_to": revision, "text": "Pilot with purchasing"},
    ).raise_for_status()
    assert (
        client.get(f"{url}/events", headers=h["lead"]).json()["items"][0]["reply_to"]
        == revision
    )
    assert (
        client.post(
            f"{url}/messages",
            headers=h["lead"],
            json={
                "kind": "reply",
                "reply_to": 1,
                "text": "Not a discussion message",
            },
        ).status_code
        == 404
    )
    client.post(
        f"{url}/messages",
        headers=h["lead"],
        json={"kind": "feedback", "text": "Include operational costs"},
    ).raise_for_status()
    current = client.get(url, headers=h["product"]).raise_for_status().json()
    _finish(client, base, current, "product_discussion", h["product"])
    assert client.get(f"{base}/work?mine=true", headers=h["qa"]).json()["items"] == []
    assert (
        client.get(f"{base}/work", headers=h["product"]).json()["items"][0][
            "done_steps"
        ]
        == 3
    )
    assert (
        client.get(
            f"{url}/events",
            headers=h["lead"],
            params={"before": revision},
        ).json()["items"][0]["revision"]
        < revision
    )

    management = f"{ADMIN}/{project['id']}/delivery/team"
    previous_team = client.get(management, headers=admin).json()
    remaining = [
        member for member in policy["member_ids"] if member != people["product"].user_id
    ]
    client.put(
        f"{ADMIN}/{project['id']}",
        headers=admin,
        json={**policy, "member_ids": remaining, "revision": 1},
    ).raise_for_status()
    assert client.get(url, headers=h["product"]).status_code == 404
    client.put(
        f"{ADMIN}/{project['id']}",
        headers=admin,
        json={**policy, "revision": 2},
    ).raise_for_status()
    assert client.get(f"{base}/work", headers=h["product"]).status_code == 403
    assert (
        client.put(
            management,
            headers=admin,
            json={"revision": previous_team["revision"], "members": []},
        ).status_code
        == 409
    )
    team(assignments).raise_for_status()
    assert client.get(url, headers=h["product"]).status_code == 200


def test_delivery_restore_retains_work_and_expires_role_authorizations(
    collaboration, tmp_path
):
    client, _, _, h, _, _, _, base, _, _ = collaboration
    work = (
        client.post(
            f"{base}/work",
            headers=h["lead"],
            json={
                "kind": "coordination",
                "title": "Discuss the delivery window",
                "brief": "Coordinate the affected teams",
            },
        )
        .raise_for_status()
        .json()
    )
    original, recovered = (
        tmp_path / "delivery-backup",
        tmp_path / "delivery-recovered",
    )
    backup_control(tmp_path, original)
    verify_control(original)
    restore_control(original, recovered)
    with connect_hub_database(recovered / "control.db") as db:
        assert not db.execute("SELECT * FROM hub_delivery_roles").fetchall()
        assert (
            db.execute(
                "SELECT kind FROM hub_delivery_work WHERE work_id = ?",
                (work["work_id"],),
            ).fetchone()[0]
            == "coordination"
        )
        assert db.execute("SELECT COUNT(*) FROM hub_delivery_events").fetchone()[0] == 1


def test_standalone_quality_and_parallel_handoffs(collaboration):
    client, _, employees, h, _, _, _, base, _, _ = collaboration
    quality = (
        client.post(
            f"{base}/work",
            headers=h["qa"],
            json={
                "kind": "quality",
                "title": "Quarterly baseline",
                "brief": "Verify the core workflows",
            },
        )
        .raise_for_status()
        .json()
    )
    for stage, reference in (
        ("test_cases", "CASE-17"),
        ("baseline", "RUN-18"),
        ("test_report", "REPORT-21"),
    ):
        quality = _assign(client, base, quality, stage, h["qa"], employees["qa"])
        quality = _finish(client, base, quality, stage, h["qa"], reference=reference)
    assert all(stage["state"] == "done" for stage in quality["stages"])

    work = (
        client.post(
            f"{base}/work",
            headers=h["lead"],
            json={
                "kind": "coordination",
                "title": "Improve renewal process",
                "brief": "Assess impact across teams",
            },
        )
        .raise_for_status()
        .json()
    )
    assert [stage["key"] for stage in work["stages"] if stage["ready"]] == [
        "coordinate_product",
        "coordinate_engineering",
        "coordinate_qa",
    ]
    work = _assign(client, base, work, "lead_review", h["lead"], employees["lead"])
    _change(client, base, work, "lead_review", "start", h["lead"], expect=409)
    for stage, person in (
        ("coordinate_product", "product"),
        ("coordinate_qa", "qa"),
        ("coordinate_engineering", "engineer"),
    ):
        work = _assign(client, base, work, stage, h["lead"], employees[person])
        work = _finish(client, base, work, stage, h[person])
    work = _finish(client, base, work, "lead_review", h["lead"])
    assert all(stage["state"] == "done" for stage in work["stages"])
