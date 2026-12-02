"""Locally retain scoped, provider-reported usage separately from plans and invoices."""

import json
from datetime import datetime, timedelta, timezone

from . import vast


def save(project, backend, resource_id, observation):
    body = json.dumps(observation, allow_nan=False, sort_keys=True)
    with vast._locked(project) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS paid_usage (
                   backend TEXT NOT NULL, resource_id TEXT NOT NULL, observation TEXT NOT NULL)""")
        db.execute("INSERT INTO paid_usage VALUES(?,?,?)", (backend, resource_id, body))
    return observation


def latest(db, backend):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='paid_usage'").fetchone():
        return {}
    rows = db.execute(
        """SELECT resource_id, observation FROM paid_usage
                      WHERE backend=? AND rowid IN (SELECT MAX(rowid) FROM paid_usage
                      WHERE backend=? GROUP BY resource_id)""",
        (backend, backend),
    )
    return {rid: json.loads(body) for rid, body in rows}


def _utc_hour(value):
    dt = datetime.fromisoformat(value)
    if dt.utcoffset() != timedelta(0) or dt.minute or dt.second or dt.microsecond:
        raise ValueError(
            "specify an explicit UTC hour boundary, such as 2026-01-03T08:00:00Z"
        )
    return dt


def modal_usage(project, batch, since, until):
    from . import modal_control

    start, end = _utc_hour(since), _utc_hour(until)
    now = datetime.now(timezone.utc)
    if not timedelta(0) < end - start <= timedelta(days=7) or end > now:
        raise ValueError(
            "select up to seven completed days between two UTC hour boundaries"
        )
    profile, plan = modal_control._context(project, batch)
    lease = modal_control.require_plan(project, batch, profile, plan)
    if not lease["sandbox_id"]:
        raise ValueError(
            "an attributable provider Sandbox is required to request usage"
        )
    from . import modal_sdk

    tags = modal_control._tags(plan)
    try:
        # The SDK aggregates by these complete tag values within the pinned App.
        _, app = modal_sdk.existing_app(profile)
        groups = list(
            app.sandboxes.stats(
                since=start, until=end, tags=tags, group_by_tags=list(tags)
            )
        )
    except Exception:
        raise ValueError("Modal could not confirm usage for this interval") from None
    if len(groups) > 1 or (groups and groups[0].tags != tags):
        raise ValueError("usage response differs from the authorized batch tags")
    amount = (
        str(vast._amount(groups[0].cost, "reported Sandbox cost")) if groups else None
    )
    return save(
        project,
        "modal",
        batch,
        {
            "amount_usd": amount,
            "since": start.isoformat(),
            "until": end.isoformat(),
            "observed_at": now.isoformat(),
            "scope": "Sandbox compute for matching batch tags, before credits or reservations",
        },
    )
