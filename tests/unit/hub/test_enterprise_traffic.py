# -*- coding: utf-8 -*-
from datetime import datetime, timezone

from qwenpaw.hub import operations


def test_enterprise_traffic_groups_only_recorded_events_in_the_requested_utc_window(
    tmp_path,
    monkeypatch,
):
    store = operations.HubOperationsStore(tmp_path / "hub.sqlite", tmp_path)

    def record(at, query_id, action="enterprise.query", **detail):
        monkeypatch.setattr(operations, "utc_now", lambda: at)
        store.record(
            actor_user_id="employee",
            actor_username="private username",
            action=action,
            resource_type="enterprise_query",
            resource_id=query_id,
            detail=detail,
        )

    record(
        "2026-12-09T23:59:59+00:00",
        "1" * 32,
        source="jira_console",
        status=500,
    )
    record(
        "2026-12-10T00:00:00+00:00",
        "2" * 32,
        source="jira_console",
        status=200,
    )
    record(
        "2026-12-10T00:00:00+00:00",
        "2" * 32,
        "enterprise.read",
        service="jira",
        status=403,
    )
    record("2026-12-12T11:01:00+00:00", "3" * 32, status=504)
    record(
        "2026-12-12T11:01:00+00:00",
        "4" * 32,
        source="private marker",
        status="500",
    )
    record("2026-12-12T11:01:00+00:00", "invalid", status=504)
    record("2026-12-12T11:01:01+00:00", "5" * 32, status=504)

    observed = datetime(2026, 12, 12, 11, 1, tzinfo=timezone.utc)
    report = store.enterprise_traffic(3, observed)
    assert report["days"] == [
        {"date": "2026-12-10", "total": 1, "failed": 0},
        {"date": "2026-12-11", "total": 0, "failed": 0},
        {"date": "2026-12-12", "total": 2, "failed": 1},
    ]
    assert report["queries"] == {"total": 3, "failed": 1}
    assert report["sources"]["assistant"] == {"total": 1, "failed": 1}
    assert report["sources"]["other"] == {"total": 1, "failed": 0}
    assert report["services"]["jira"] == {"total": 1, "failed": 1}
    assert "private" not in repr(report)
