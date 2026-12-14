"""Current project authority for a previously queued specialist invocation."""

from .database import utc_now


def current_subtask_authority(db, task) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM hub_delivery_work AS w "
            "JOIN hub_enterprise_projects AS p ON p.project_id = w.project_id "
            "JOIN hub_enterprise_project_members AS m ON m.project_id = w.project_id "
            "JOIN hub_users AS u ON u.user_id = m.owner_user_id "
            "JOIN hub_delivery_roles AS r ON r.project_id = w.project_id AND r.owner_user_id = u.user_id "
            "WHERE w.work_id = ? AND u.user_id = ? AND u.disabled = 0 AND u.deleted_at IS NULL "
            "AND u.token_version = ? AND p.active = 1 AND p.policy_epoch = ? "
            "AND m.membership_epoch = ? AND r.grant_id IN (SELECT value FROM json_each(?)) LIMIT 1",
            (
                task["work_id"],
                task["requested_by"],
                task["token_version"],
                task["policy_epoch"],
                task["membership_epoch"],
                task["grants_json"],
            ),
        ).fetchone()
        is not None
    )


def require_subtask_model_access(db, identity, model_id, request_id=None):
    job = db.execute(
        "SELECT * FROM hub_delivery_subtasks WHERE subtask_id = ? AND claim_id = ? "
        "AND requested_by = ? AND model_id = ? AND state = 'running' AND lease_until > ?",
        (
            identity["delivery_subtask_id"],
            identity["delivery_claim"],
            identity["user_id"],
            model_id,
            utc_now(),
        ),
    ).fetchone()
    if (
        job is None
        or job["model_request_id"] != request_id
        or not current_subtask_authority(db, job)
    ):
        raise PermissionError("Delivery specialist authorization changed")
    return job
