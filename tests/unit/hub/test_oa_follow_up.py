# -*- coding: utf-8 -*-
from datetime import datetime, timedelta, timezone

import pytest

from qwenpaw.hub.oa_follow_up import follow_up_page


@pytest.mark.parametrize(
    ("hours", "deadline"),
    [(0, "overdue"), (24, "within_24h"), (25, "later"), (None, "unknown")],
)
def test_follow_up_uses_the_observation_instant_at_deadline_boundaries(
    hours,
    deadline,
):
    observed = datetime(2026, 12, 11, tzinfo=timezone.utc)
    current = {"request_key": "tracked-request", "state": "APPROVED"}
    if hours is not None:
        current["expires_at"] = (observed + timedelta(hours=hours)).isoformat()
    page = {
        "items": [{"request_key": "tracked-request", "order_id": "OA-1"}],
        "next_cursor": None,
    }
    result = follow_up_page(page, [current], observed)
    assert result["items"][0]["deadline"] == deadline
    assert result["observed_at"] == observed.isoformat()


def test_follow_up_flags_unsuccessful_business_outcomes_and_keeps_unknown_rows_redacted():
    page = {
        "items": [
            {"request_key": "receipt", "order_id": "OA-1"},
            {"request_key": "review", "order_id": "OA-2"},
            {"request_key": "other", "order_id": "OA-PRIVATE"},
        ],
        "next_cursor": "other",
    }
    rows = [
        {"state": "SUCCEEDED", "reason": "stale_receipt"},
        {"state": "RECONCILED", "reason": "not_applied"},
        {"state": "UNAVAILABLE"},
    ]
    result = follow_up_page(
        page,
        rows,
        datetime(2026, 12, 11, tzinfo=timezone.utc),
    )
    assert [row["bucket"] for row in result["items"]] == [
        "attention",
        "attention",
        "unconfirmed",
    ]
    assert result["items"][-1] == {
        "request_key": "other",
        "bucket": "unconfirmed",
        "state": "UNAVAILABLE",
    }
    assert result["counts"] == {
        "ready": 0,
        "waiting": 0,
        "attention": 2,
        "finished": 0,
        "unconfirmed": 1,
    }
