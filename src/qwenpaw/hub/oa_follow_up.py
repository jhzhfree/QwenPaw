# -*- coding: utf-8 -*-
"""Summarize confirmed gateway states within one employee history page."""

from datetime import datetime, timedelta

_BUCKETS = {
    "APPROVED": "ready",
    "PENDING": "waiting",
    "EXECUTING": "waiting",
    "UNKNOWN": "attention",
    "EXPIRED": "attention",
    "STALE": "attention",
    "FAILED": "attention",
    "REJECTED": "finished",
    "SUCCEEDED": "finished",
    "RECONCILED": "finished",
    "WITHDRAWN": "finished",
    "CANCELLED": "finished",
}


def follow_up_page(
    page: dict,
    statuses: list[dict[str, str]],
    observed: datetime,
) -> dict:
    counts = dict.fromkeys(_BUCKETS.values(), 0)
    counts["unconfirmed"] = 0
    items = []
    for request, current in zip(page["items"], statuses, strict=True):
        state = current["state"]
        reason = current.get("reason")
        bucket = "attention" if reason else _BUCKETS.get(state, "unconfirmed")
        item = {
            "request_key": request["request_key"],
            "state": state,
            "bucket": bucket,
        }
        if reason:
            item["reason"] = reason
        if bucket != "unconfirmed":
            item["order_id"] = request["order_id"]
        if "expires_at" in current:
            item["expires_at"] = current["expires_at"]
        if state in ("APPROVED", "PENDING"):
            item["deadline"] = "unknown"
            if "expires_at" in current:
                remaining = (
                    datetime.fromisoformat(current["expires_at"]) - observed
                )
                if remaining <= timedelta():
                    item["deadline"] = "overdue"
                elif remaining <= timedelta(hours=24):
                    item["deadline"] = "within_24h"
                else:
                    item["deadline"] = "later"
        counts[bucket] += 1
        items.append(item)
    return {
        "items": items,
        "counts": counts,
        "observed_at": observed.isoformat(),
        "next_cursor": page["next_cursor"],
    }
