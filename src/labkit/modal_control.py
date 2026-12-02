"""Single-use authorization for one Sandbox and retained bytes on an existing Volume."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from contextlib import closing

from . import modal_backend as backend, remote, remote_evidence, snapshots, vast

_SCHEMA = """CREATE TABLE IF NOT EXISTS modal_leases(
 id TEXT PRIMARY KEY, terms TEXT NOT NULL, state TEXT NOT NULL, sandbox_id TEXT UNIQUE,
 created REAL NOT NULL, deadline REAL, exit_code INTEGER, note TEXT)"""
_AMBIGUOUS = {"STAGING", "CREATING", "UNKNOWN_CREATE", "STOPPING"}


def outstanding(db):
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='modal_leases'"
    ).fetchone():
        return []
    return [
        {
            "max_concurrent": json.loads(terms)["budget"]["max_concurrent"],
            "ambiguous": state in _AMBIGUOUS,
        }
        for terms, state in db.execute(
            "SELECT terms,state FROM modal_leases WHERE state NOT IN ('PLANNED','RELEASED')"
        )
    ]


def _lease(db, batch):
    row = db.execute("SELECT * FROM modal_leases WHERE id=?", (batch,)).fetchone()
    if row is None:
        raise ValueError("unknown Modal authorization")
    rec = dict(row)
    rec["terms"] = json.loads(rec["terms"])
    return rec


def _display(rec):
    return {
        "batch_id": rec["id"],
        "state": rec["state"],
        "sandbox_id": rec["sandbox_id"],
        "deadline": rec["deadline"],
        "exit_code": rec["exit_code"],
        "note": rec["note"],
        **rec["terms"]["estimate"],
        "retained_volume_id": rec["terms"]["volume_id"],
    }


def lease_records(project):
    path = vast._ledger_path(project)
    if not path.exists():
        return []
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='modal_leases'"
        ).fetchone():
            return []
        from .paid_usage import latest

        usage = latest(db, "modal")
        return [
            {**_display(_lease(db, r[0])), "reported_usage": usage.get(r[0])}
            for r in db.execute("SELECT id FROM modal_leases ORDER BY created")
        ]


def register(project, batch, p, plan):
    with vast._locked(project) as db:
        db.execute(_SCHEMA)
        terms = {
            **p,
            "ledger": vast._authority(project),
            "plan_sha256": snapshots.digest(plan),
            "estimate": backend.quote(p),
        }
        with db:
            db.execute(
                "INSERT OR IGNORE INTO modal_leases(id,terms,state,created) VALUES(?,?,'PLANNED',?)",
                (batch, remote._dump(terms), time.time()),
            )
        if _lease(db, batch)["terms"] != terms:
            raise ValueError("Modal intent already exists with different terms")


def require_plan(project, batch, p, plan):
    with vast._locked(project) as db:
        row = _lease(db, batch)
        _match(row, p, plan)
        return row


def _match(record, p, plan):
    terms = dict(record["terms"])
    terms.pop("ledger")
    if terms != {
        **p,
        "plan_sha256": snapshots.digest(plan),
        "estimate": backend.quote(p),
    }:
        raise ValueError("Modal journal, snapshot and financial terms differ")


def provider(p, *, purpose="compute"):
    from .modal_sdk import Provider

    try:
        return Provider(p, purpose=purpose)
    except Exception:
        raise ValueError(
            "Modal provider unavailable; inspect SDK, profile, account and existing object identities"
        ) from None


def _context(project, batch):
    row = remote._batch(project, batch)
    if row["backend"] != "modal":
        raise ValueError("batch does not belong to Modal")
    p = json.loads(row["locator"])
    plan = backend.plan_from(row)
    require_plan(project, batch, p, plan)
    if [j["id"] for j in remote.list_jobs(project, batch)] != plan["run_ids"]:
        raise ValueError("Modal job journal differs from original cohort")
    return p, plan


def _tags(plan):
    return {
        "labkit_batch": plan["batch_id"],
        "labkit_plan": snapshots.digest(plan),
        "labkit_queue": plan["queue_id"],
        "labkit_volume": plan["volume_id"],
        "labkit_image": plan["image_id"],
        "labkit_app": plan["app_id"],
    }


def _id(value):
    if not isinstance(value, str) or not re.fullmatch(r"sb-[A-Za-z0-9]+", value):
        raise ValueError("invalid Modal Sandbox ID")
    return value


def _change(project, batch, state, *, note=None, sandbox_id=None, exit_code=None):
    with vast._locked(project) as db:
        with db:
            db.execute(
                "UPDATE modal_leases SET state=?,note=?,sandbox_id=COALESCE(?,sandbox_id),exit_code=COALESCE(?,exit_code) WHERE id=?",
                (state, note, sandbox_id, exit_code, batch),
            )
        return _display(_lease(db, batch))


def _owned(project, batch):
    with vast._locked(project) as db:
        r = _lease(db, batch)
        vast._require_authority(project, r)
        return r


def authorize(project, batch, *, confirm=None, retain=False):
    p, plan = _context(project, batch)
    if confirm is None:
        return {
            **_display(require_plan(project, batch, p, plan)),
            "plan_sha256": snapshots.digest(plan),
            "snapshot": plan["snapshot"],
            "run_ids": plan["run_ids"],
            "seeds": [c["seed"] for c in plan["manifest"]["configs"]],
            "environment": p["environment"],
            "app_id": p["app_id"],
            "image_id": p["image_id"],
            "resources": {k: p[k] for k in ("gpu", "cpu", "memory_mib", "timeout")},
            "budget": p["budget"],
            "estimated_input_files": len(plan["manifest"]["files"]),
        }
    if confirm != batch or retain is not True:
        raise ValueError("authorize this exact batch and its retained Volume storage")
    with remote._lock(project, batch, purpose="modal-spend"):
        _owned(project, batch)
        # Native construction hydrates existing resources only. No create or upload
        # can happen before the following single-use ledger transition commits.
        api = provider(p)
        with vast._locked(project) as db:
            rec = _lease(db, batch)
            vast._require_authority(project, rec)
            _match(rec, p, plan)
            if rec["state"] != "PLANNED":
                raise ValueError(
                    "Modal intent already consumed; reconcile before another decision"
                )
            now = time.time()
            if not 0 <= now - p["budget"]["quoted_at"] <= 86400:
                raise ValueError(
                    "Modal researcher-supplied rate quote is stale or in the future"
                )
            other = outstanding(db) + [
                {
                    "max_concurrent": r["terms"]["max_concurrent"],
                    "ambiguous": r["state"] in {"SUBMITTING", "UNKNOWN_CREATE"},
                }
                for r in vast._records(db)
                if r["state"] not in {"PLANNED", "DESTROYED"}
            ]
            if any(r["ambiguous"] for r in other) or len(other) >= min(
                [p["budget"]["max_concurrent"]] + [r["max_concurrent"] for r in other]
            ):
                raise ValueError(
                    "outstanding or uncertain paid resources prevent another authorization"
                )
            deadline = now + p["timeout"]
            with db:
                db.execute(
                    "UPDATE modal_leases SET state='STAGING',deadline=? WHERE id=?",
                    (deadline, batch),
                )
        remote._update(
            project, "UPDATE batches SET phase='SUBMITTING' WHERE id=?", (batch,)
        )
        try:
            api.upload(project, plan)
        except Exception:
            _change(
                project,
                batch,
                "UPLOAD_ONLY",
                note="Volume writes may have incurred storage charges; no create issued",
            )
            raise ValueError(
                "Modal input upload unconfirmed; preserve and inspect retained storage"
            ) from None
        remaining = int(deadline - time.time())
        if remaining < 1:
            _change(
                project,
                batch,
                "UPLOAD_ONLY",
                note="Authorization expired before compute creation",
            )
            raise ValueError(
                "authorization expired during upload; no Sandbox was submitted"
            )
        _change(
            project,
            batch,
            "CREATING",
            note="A Sandbox create may have reached provider",
        )
        try:
            sandbox_id = _id(api.create(plan, remaining, _tags(plan)))
            result = _change(project, batch, "RUNNING", sandbox_id=sandbox_id)
        except Exception:
            _change(
                project,
                batch,
                "UNKNOWN_CREATE",
                note="Create or acknowledgement uncertain; never reissue",
            )
            raise ValueError(
                "uncertain Modal create; reconcile this batch against provider inventory"
            ) from None
        remote._update(
            project, "UPDATE batches SET phase='ACCEPTED' WHERE id=?", (batch,)
        )
        return result


def _observe(project, batch, provided=None):
    p, plan = _context(project, batch)
    rec = _owned(project, batch)
    state = rec["state"]
    if state == "STAGING":
        # The per-batch spending lock excludes an uploader still in progress.
        return _change(
            project,
            batch,
            "UPLOAD_ONLY",
            note="Uploader interrupted before any sandbox create",
        )
    if state in {"PLANNED", "UPLOAD_ONLY", "RELEASED", "TERMINATED"}:
        return _display(rec)
    api = provider(p, purpose="lifecycle")
    sid = rec["sandbox_id"]
    tags = _tags(plan)
    if provided is not None and sid is not None and provided != sid:
        raise ValueError("cannot replace an established Sandbox ID")
    try:
        exited_only = False
        if sid is None:
            if provided is None:
                raise ValueError(
                    "ambiguous create requires an explicitly observed provider ID"
                )
            sid = _id(provided)
            candidates = api.candidates(tags)
            if candidates != [sid]:
                if candidates:
                    raise ValueError("multiple or conflicting active Sandboxes")
                # Modal lists running Sandboxes only. A directly observed terminal
                # ID can establish attribution without enabling termination of an
                # unlisted active resource.
                exited_only = True
        exit_code = api.observe(sid, tags)
        if exited_only and exit_code is None:
            raise ValueError("active Sandbox absent from the authorized app inventory")
        if exit_code is not None and type(exit_code) is not int:
            raise ValueError("invalid provider exit code")
    except Exception:
        raise ValueError(
            "Sandbox identity or status unconfirmed; retain current state and reconcile"
        ) from None
    state = (
        "TERMINATED"
        if exit_code is not None
        else ("STOPPING" if state == "STOPPING" else "RUNNING")
    )
    result = _change(project, batch, state, sandbox_id=sid, exit_code=exit_code)
    remote._update(project, "UPDATE batches SET phase='ACCEPTED' WHERE id=?", (batch,))
    return result


def reconcile(project, batch, *, provider_id=None):
    with remote._lock(project, batch, purpose="modal-spend"):
        return _observe(project, batch, provider_id)


def cancel(project, batch, confirm, *, retry_unconfirmed=False):
    if confirm != batch:
        raise ValueError("cancellation requires confirmation of the entire Modal batch")
    with remote._lock(project, batch, purpose="modal-spend"):
        rec = _observe(project, batch)
        if rec["state"] in {"TERMINATED", "RELEASED"} or (
            rec["state"] == "STOPPING" and retry_unconfirmed is not True
        ):
            return rec
        if rec["state"] not in {"STOPPING", "RUNNING"}:
            raise ValueError("no attributable running Sandbox to terminate")
        p, _ = _context(project, batch)
        api = provider(p, purpose="lifecycle")
        _change(
            project,
            batch,
            "STOPPING",
            note="Termination unconfirmed; reconcile until provider reports exit",
        )
        try:
            api.terminate(rec["sandbox_id"])
        except Exception:
            raise ValueError(
                "Modal termination acknowledgement missing; reconcile, provider timeout remains"
            ) from None
        return _observe(project, batch)


def release(project, batch, confirm, *, accept_incomplete=None):
    if accept_incomplete is not None and accept_incomplete != batch:
        raise ValueError(
            "incomplete evidence acknowledgment requires the exact batch ID"
        )
    if confirm != batch:
        raise ValueError(
            "acknowledge continued charges for this batch's retained storage"
        )
    with remote._lock(project, batch, purpose="modal-spend"):
        rec = _observe(project, batch)
        if rec["state"] == "RELEASED":
            return rec
        if rec["state"] not in {"TERMINATED", "UPLOAD_ONLY"}:
            raise ValueError(
                "compute termination must be confirmed before financial release"
            )
        missing = []
        if rec["state"] == "TERMINATED":
            for job in remote.list_jobs(project, batch):
                try:
                    v = remote_evidence.verify_import(project, job["id"])
                    complete = (
                        job["sync"] == "VERIFIED" and v["snapshot"] == job["snapshot"]
                    )
                except (ValueError, OSError, sqlite3.Error):
                    complete = False
                if not complete:
                    missing.append(job["id"])
            if missing and accept_incomplete != batch:
                raise ValueError(
                    "retrieve and verify all results or explicitly accept incomplete evidence"
                )
        else:
            remote._update(
                project, "UPDATE batches SET phase='ABORTED' WHERE id=?", (batch,)
            )
        return _change(
            project,
            batch,
            "RELEASED",
            note="Operator retains Volume bytes and accepts ongoing storage charges"
            + (f"; accepted incomplete evidence for {missing}" if missing else ""),
        )
