"""Client-side remote intents and reconciliation. Only the host admits processes."""

from __future__ import annotations

import fcntl
import json
import os
import re
import sqlite3
import time
import uuid
from contextlib import ExitStack, contextmanager, nullcontext
from pathlib import Path

from . import execution, tracking

TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED", "INTERRUPTED"}
_LOCATOR = {"host", "root", "python", "port", "ssh_config", "known_hosts"}
_SCHEMA = """
CREATE TABLE IF NOT EXISTS batches (
    id TEXT PRIMARY KEY, backend TEXT NOT NULL, profile TEXT NOT NULL,
    locator TEXT NOT NULL, snapshot TEXT NOT NULL, manifest TEXT NOT NULL,
    jobs INTEGER NOT NULL, phase TEXT NOT NULL, queue_id TEXT, instance_id INTEGER,
    created TEXT NOT NULL, lease_deadline REAL);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY, batch TEXT NOT NULL REFERENCES batches(id),
    ordinal INTEGER NOT NULL, name TEXT NOT NULL, seed INTEGER NOT NULL,
    observed TEXT, connection TEXT NOT NULL DEFAULT 'UNCONTACTED',
    sync TEXT NOT NULL DEFAULT 'PENDING', cancel INTEGER NOT NULL DEFAULT 0,
    updated TEXT, UNIQUE(batch,ordinal));
"""


def _path(project):
    base = execution._database(project).parent
    target = base / "remote.sqlite3"
    if target.is_symlink():
        raise ValueError("remote journal cannot be a symbolic link")
    return target


@contextmanager
def _db(project, *, create=False):
    path = _path(project)
    if create:
        execution.initialize(project)
    elif not path.is_file():
        raise ValueError("no remote submission journal in project")
    db = sqlite3.connect(
        path.as_uri() + ("?mode=rwc" if create else "?mode=rw"), uri=True, timeout=30
    )
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys=ON")
        if create:
            db.executescript(_SCHEMA)
        db.execute("BEGIN IMMEDIATE" if create else "BEGIN")
        yield db
        db.commit()
    finally:
        db.close()


def read_profile(project, name):
    if not isinstance(name, str) or not re.fullmatch(
        r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", name
    ):
        raise ValueError("a named execution profile is required")
    with tracking._plain_reader(Path(project) / "labkit.profiles.json") as src:
        body = src.read(1024 * 1024 + 1)
    if len(body) > 1024 * 1024:
        raise ValueError("profile file exceeds 1 MiB")
    profiles = tracking._json(body)
    if not isinstance(profiles, dict) or not isinstance(profiles.get(name), dict):
        raise ValueError(f"profile {name!r} is missing")
    return dict(profiles[name])


def profile(project, name, backend=None):
    item = read_profile(project, name)
    kind = item.get("backend", "ssh")
    if kind == "modal" and backend in (None, kind):
        from . import modal_backend

        validated = modal_backend.profile(project, name)
        return kind, validated, item
    allowed = _LOCATOR | {"backend", "files", "dependencies", "inputs"}
    if kind == "vast":
        allowed |= {"instance_id", "authorize_existing_instance"}
        if type(item.get("instance_id")) is not int or item["instance_id"] < 1:
            raise ValueError("Vast profile requires a positive integer instance_id")
    if (
        kind not in {"ssh", "vast"}
        or (backend and backend != kind)
        or set(item) - allowed
    ):
        raise ValueError("invalid or incompatible execution profile fields")
    for key in ("files", "dependencies", "inputs"):
        values = item.get(key, [])
        if not isinstance(values, list) or not all(isinstance(s, str) for s in values):
            raise ValueError(f"profile {key} must list explicit project-relative files")
    locator = {k: item[k] for k in _LOCATOR if k in item}
    if not {"host", "root", "python"} <= locator.keys():
        raise ValueError("execution profile requires host, root and python")
    for key in ("known_hosts", "ssh_config"):
        if key in locator:
            if not isinstance(locator[key], str):
                raise ValueError(f"profile {key} must be a path")
            locator[key] = str((Path(project) / locator[key]).resolve(strict=True))
    from .ssh import SSHTransport

    SSHTransport(locator)  # Validate the address and interpreter without connecting.
    return kind, locator, item


def _ids(batch, n):
    if not isinstance(batch, str) or not re.fullmatch("[0-9a-f]{32}", batch):
        raise ValueError("submission ID must be 32 lowercase hexadecimal digits")
    return [uuid.uuid5(uuid.UUID(hex=batch), str(i)).hex for i in range(n)]


def _dump(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def prepare(
    project, configs, *, backend, name, jobs, submission_id=None, dry_run=False
):
    from . import snapshots

    if type(jobs) is not int or not 1 <= jobs <= 65535:
        raise ValueError("remote jobs must be an integer from 1 through 65535")
    if backend == "modal":
        from . import modal_backend

        return modal_backend.prepare(
            project,
            configs,
            name=name,
            jobs=jobs,
            submission_id=submission_id,
            dry_run=dry_run,
        )
    kind, locator, item = profile(project, name, backend)
    configs = list(configs)
    if not configs:
        raise ValueError("empty remote design")
    manifest = snapshots.build(
        project,
        configs,
        files=item.get("files", []),
        dependencies=item.get("dependencies", []),
        inputs=item.get("inputs", []),
        cache=not dry_run,
    )
    digest = snapshots.digest(manifest)
    if dry_run:
        return {
            "backend": kind,
            "profile": name,
            "planned": len(configs),
            "snapshot": digest,
            "files": manifest["files"],
            "dry_run": True,
        }
    batch = submission_id if submission_id is not None else uuid.uuid4().hex
    ids = _ids(batch, len(configs))
    instance = item.get("instance_id")
    if kind == "vast" and (
        type(item.get("authorize_existing_instance")) is not int
        or item["authorize_existing_instance"] != instance
    ):
        raise ValueError(
            "authorize_existing_instance must name this already-running Vast instance"
        )
    identity = (kind, name, _dump(locator), digest, _dump(manifest), jobs, instance)
    result = {
        "batch_id": batch,
        "run_ids": ids,
        "snapshot": digest,
        "planned": len(ids),
        "backend": kind,
    }
    execution.initialize(project)
    # Serialize claims for this ID before attaching it to a financial lease.
    # This lock is independent of the host reconciliation / cleanup lock.
    with _lock(project, batch, purpose="prepare"):
        if _path(project).exists():
            with _db(project) as db:
                row = db.execute(
                    "SELECT backend,profile,locator,snapshot,manifest,jobs,instance_id FROM batches WHERE id=?",
                    (batch,),
                ).fetchone()
                registered = list(
                    db.execute(
                        "SELECT id,ordinal,name,seed FROM jobs WHERE batch=? ORDER BY ordinal",
                        (batch,),
                    )
                )
            if row is not None:
                if tuple(row) != identity:
                    raise ValueError(
                        "submission ID already belongs to a different design or destination"
                    )
                expected = [
                    (rid, i, c["name"], c["seed"])
                    for i, (rid, c) in enumerate(zip(ids, configs, strict=True))
                ]
                if [tuple(r) for r in registered] != expected:
                    raise ValueError(
                        "stored remote submission cohort differs from its manifest"
                    )
                return result
        with execution._connection(project) as db:
            collision = db.execute(
                "SELECT 1 FROM runs WHERE batch_id=? OR id=? OR id IN (SELECT value FROM json_each(?)) LIMIT 1",
                (batch, batch, _dump(ids)),
            ).fetchone()
        if collision:
            raise ValueError(
                "remote submission ID collides with an existing local run or batch"
            )
        guard = nullcontext()
        if kind == "vast":
            from .vast import submission_guard

            guard = submission_guard(project, instance, ids)
        with guard as deadline, _db(project, create=True) as db:
            db.execute(
                "INSERT INTO batches(id,backend,profile,locator,snapshot,manifest,jobs,instance_id,phase,created,lease_deadline) VALUES(?,?,?,?,?,?,?,?,'PREPARED',?,?)",
                (batch, *identity, execution._now(), deadline),
            )
            db.executemany(
                "INSERT INTO jobs(id,batch,ordinal,name,seed) VALUES(?,?,?,?,?)",
                [
                    (rid, batch, i, c["name"], c["seed"])
                    for i, (rid, c) in enumerate(zip(ids, configs, strict=True))
                ],
            )
    return result


def _batch(project, batch):
    with _db(project) as db:
        row = db.execute("SELECT * FROM batches WHERE id=?", (batch,)).fetchone()
        if row is None:
            raise ValueError(f"unknown remote batch {batch}")
        return dict(row)


@contextmanager
def _lock(project, batch, *, purpose="remote"):
    _ids(batch, 0)
    filename = _path(project).parent / (purpose + "-" + batch + ".lock")
    fd = os.open(filename, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _connection(row, *, require_active=False):
    from .ssh import SSHTransport

    transport = SSHTransport(json.loads(row["locator"]))
    if row["backend"] == "vast" and require_active:
        from .vast import VastAPI

        instance = VastAPI().instance(row["instance_id"])
        host, port = transport.endpoint()
        if (
            instance["id"] != row["instance_id"]
            or instance["actual_status"] != "running"
            or (host, port) != (instance["ssh_host"], instance["ssh_port"])
        ):
            raise ValueError(
                "Vast instance status or SSH endpoint differs from the authorized running instance"
            )
    return transport


def doctor(project, name):
    kind, locator, item = profile(project, name)
    if kind == "modal":
        return {
            "backend": kind,
            "profile": name,
            "configuration": locator,
            "provider_contacted": False,
        }
    transport = _connection(
        {
            "backend": kind,
            "locator": _dump(locator),
            "instance_id": item.get("instance_id"),
        },
        require_active=True,
    )
    return transport.call("doctor", {})


def _update(project, stmt, params):
    with _db(project) as db:
        db.execute(stmt, params)


def _session(project, row, transport):
    from .snapshots import PROTOCOL, PACKAGE_VERSION

    info = transport.call("doctor", {})
    qid = info.get("queue_id")
    if not isinstance(qid, str) or not re.fullmatch("[0-9a-f]{32}", qid):
        raise ValueError("remote host has no valid queue identity")
    if (
        info.get("protocol") != PROTOCOL
        or info.get("labkit_version") != PACKAGE_VERSION
    ):
        raise ValueError("remote LabKit protocol or package version mismatch")
    if row["queue_id"] is None:
        _update(project, "UPDATE batches SET queue_id=? WHERE id=?", (qid, row["id"]))
    elif qid != row["queue_id"]:
        raise ValueError(
            "remote queue identity changed; preserve both stores and inspect the host"
        )

    def call(op, payload, **kwargs):
        result = transport.call(op, {**payload, "queue_id": qid}, **kwargs)
        if result.get("queue_id") != qid:
            raise ValueError("operation response came from a different queue")
        return result

    return call


@contextmanager
def _using(project, batch, *, launching=False, run_id=None):
    # After admission, each run's history advances independently. Transfers of
    # large artifacts must not stall monitoring or cancellation of a sibling.
    with ExitStack() as locks:
        if run_id:
            locks.enter_context(_lock(project, run_id, purpose="observe"))
        if not run_id or _batch(project, batch)["phase"] != "ACCEPTED":
            locks.enter_context(_lock(project, batch))
        row = _batch(project, batch)

        def report_connection(state):
            _update(
                project,
                "UPDATE jobs SET connection=?,updated=? WHERE id=?"
                if run_id
                else "UPDATE jobs SET connection=?,updated=? WHERE batch=?",
                (state, execution._now(), run_id or batch),
            )

        try:
            if row["backend"] == "modal":
                from . import modal_backend

                transport = modal_backend.transport(
                    project, row, require_active=launching
                )
            else:
                transport = _connection(row, require_active=launching)
            call = _session(project, row, transport)
        except (OSError, ValueError) as exc:
            report_connection("UNREACHABLE" if isinstance(exc, OSError) else "ERROR")
            raise
        try:
            yield row, call
        except (ConnectionError, TimeoutError):
            report_connection("UNREACHABLE")
            raise


def _financial_window(project, row, ids):
    if row["backend"] != "vast":
        return {}
    from .vast import admission_deadline

    deadline = admission_deadline(project, row["instance_id"], ids)
    if deadline != row["lease_deadline"]:
        raise ValueError(
            "managed lease binding changed since the experiment was staged"
        )
    return {"admit_before": deadline} if deadline is not None else {}


def send(project, batch):
    from . import snapshots

    cached = _batch(project, batch)
    if cached["backend"] == "modal":
        raise ValueError("use cloud modal authorize for a reviewed batch")
    jobs = list_jobs(project, batch)
    if cached["phase"] == "ACCEPTED":
        return {
            "batch_id": batch,
            "run_ids": [j["id"] for j in jobs],
            "snapshot": cached["snapshot"],
            "phase": "ACCEPTED",
        }
    if cached["phase"] == "ABORTED" or any(j["cancel_requested"] for j in jobs):
        raise ValueError(
            "refusing submission after cancellation; use remote recover to observe existing jobs"
        )
    _financial_window(project, cached, [j["id"] for j in jobs])
    with _using(project, batch, launching=True) as (row, call):
        if row["phase"] == "ABORTED":
            raise ValueError("staged batch was cancelled")
        if row["phase"] == "ACCEPTED":
            return {
                "batch_id": batch,
                "run_ids": [j["id"] for j in list_jobs(project, batch)],
                "snapshot": row["snapshot"],
                "phase": "ACCEPTED",
            }
        manifest = json.loads(row["manifest"])
        ids = _ids(batch, len(manifest["configs"]))
        if snapshots.digest(manifest) != row["snapshot"]:
            raise ValueError("stored snapshot digest mismatch")
        if row["phase"] != "ACCEPTED":
            files = {f["sha256"]: f["size"] for f in manifest["files"]}
            missing = call(
                "need", {"files": [{"sha256": k, "size": v} for k, v in files.items()]}
            )["missing"]
            for key in missing:
                if key not in files:
                    raise ValueError("remote requested an undeclared file")
                call(
                    "put",
                    {"sha256": key, "size": files[key]},
                    source=snapshots.blob_path(Path(project) / ".labkit/remote", key),
                )
            if any(j["cancel_requested"] for j in list_jobs(project, batch)):
                raise ValueError("cancellation prevents submission")
            bounds = _financial_window(project, row, ids)
            _update(
                project, "UPDATE batches SET phase='SUBMITTING' WHERE id=?", (batch,)
            )
        # A lost submission reply can be reconciled using the same immutable IDs.
        reply = call(
            "submit",
            {
                "batch_id": batch,
                "run_ids": ids,
                "manifest": manifest,
                "snapshot": row["snapshot"],
                "jobs": row["jobs"],
                **bounds,
            },
        )
        if (reply.get("batch_id"), reply.get("run_ids"), reply.get("snapshot")) != (
            batch,
            ids,
            row["snapshot"],
        ):
            raise ValueError("remote submission acknowledgement mismatch")
        _update(project, "UPDATE batches SET phase='ACCEPTED' WHERE id=?", (batch,))
        _update(
            project,
            "UPDATE jobs SET connection='REACHABLE',updated=? WHERE batch=?",
            (execution._now(), batch),
        )
        return {
            "batch_id": batch,
            "run_ids": ids,
            "snapshot": row["snapshot"],
            "phase": "ACCEPTED",
        }


def list_jobs(project, batch=None):
    if not _path(project).exists():
        return []
    with _db(project) as db:
        query = """SELECT j.*,b.backend,b.profile,b.snapshot,b.phase,b.instance_id,b.created,b.queue_id
                   FROM jobs j JOIN batches b ON j.batch=b.id"""
        rows = db.execute(
            query + (" WHERE j.batch=?" if batch else "") + " ORDER BY j.rowid",
            (batch,) if batch else (),
        )
        return [_display(dict(row)) for row in rows]


def _display(row):
    seen = json.loads(row.pop("observed") or "{}")
    remote_state = seen.get("state")
    state = remote_state or {"PREPARED": "PREPARED", "ABORTED": "CANCELLED"}.get(
        row["phase"], "UNKNOWN"
    )
    if row["sync"] != "VERIFIED" and row["phase"] not in ("PREPARED", "ABORTED"):
        if row["connection"] in ("UNREACHABLE", "ERROR"):
            state = "UNKNOWN"
        elif state == "SUCCEEDED":
            state = "AWAITING_SYNC"
    return {
        **row,
        "batch_id": row["batch"],
        "state": state,
        "remote_state": remote_state,
        "remote_attempts": seen.get("attempts", []),
        "progress": seen.get("progress"),
        "details": seen.get("details", {}),
        "observed_at": seen.get("observed_at"),
        "created_at": row["created"],
        "cancel_requested": bool(row["cancel"]),
    }


def find_job(project, run_id):
    if not _path(project).exists():
        return None
    with _db(project) as db:
        row = db.execute(
            "SELECT batch,ordinal FROM jobs WHERE id=?", (run_id,)
        ).fetchone()
    return tuple(row) if row else None


def record_origin(project, run):
    """Distinguish a host-native queue from an imported run, even after catalog loss."""
    with execution._connection(project) as db:
        if execution._ssh_batch(db, run["batch_id"]) is not None:
            return "host"
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='remote_imports'"
        ).fetchone():
            if db.execute(
                "SELECT 1 FROM remote_imports WHERE run_id=?", (run["id"],)
            ).fetchone():
                return "import"
    if find_job(project, run["id"]):
        return "import"
    for attempt in reversed(run["attempts"]):
        folder = execution._attempt_dir(project, run["id"], attempt["number"])
        # Historical local attempts can lack v2 receipts. The selected CLI
        # operation decides which level of evidence it requires.
        environment = tracking.read_environment(folder, verified=False)
        if environment and "remote_snapshot" in environment:
            return "import"
    return "local"


def pending_outputs(project, instance_id):
    from . import remote_evidence

    pending = []
    for job in list_jobs(project):
        if job["instance_id"] != instance_id or job["phase"] == "ABORTED":
            continue
        if job["sync"] != "VERIFIED":
            pending.append(job["id"])
        else:
            latest = status(project, job["id"])
            local = remote_evidence.verify_import(project, job["id"])
            if (
                latest["remote_state"] not in TERMINAL
                or latest["remote_state"] != local["state"]
                or latest["snapshot"] != local["snapshot"]
                or [a["admission"] for a in latest["remote_attempts"]]
                != local["admissions"]
            ):
                pending.append(job["id"])
    return pending


def require_complete_batch(project, batch):
    from . import snapshots

    imported = {}
    local_ids = set()
    if execution._database(project).is_file():
        with execution._connection(project) as db:
            local_ids = {
                r[0]
                for r in db.execute("SELECT id FROM runs WHERE batch_id=?", (batch,))
            }
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='remote_imports'"
            ).fetchone():
                imported = dict(
                    db.execute(
                        "SELECT r.id,i.snapshot FROM runs r JOIN remote_imports i ON i.run_id=r.id WHERE r.batch_id=?",
                        (batch,),
                    )
                )
    planned = None
    if _path(project).is_file():
        with _db(project) as db:
            planned = db.execute(
                "SELECT manifest,snapshot FROM batches WHERE id=?", (batch,)
            ).fetchone()
            catalog = dict(
                db.execute("SELECT id,sync FROM jobs WHERE batch=?", (batch,))
            )
    if planned is None:
        if imported or any(
            record_origin(project, execution.inspect_run(project, rid)) == "import"
            for rid in local_ids
        ):
            raise ValueError(
                "remote batch catalog missing; restore the complete project before analysis"
            )
        return
    manifest = json.loads(planned["manifest"])
    snapshot = snapshots.digest(manifest)
    if snapshot != planned["snapshot"] or any(
        digest != snapshot for digest in imported.values()
    ):
        raise ValueError("remote batch snapshot differs from its imported records")
    expected = set(_ids(batch, len(manifest["configs"])))
    if (
        local_ids != expected
        or catalog.keys() != expected
        or imported.keys() != expected
        or any(v != "VERIFIED" for v in catalog.values())
    ):
        raise ValueError(
            "remote cohort is incomplete; reconcile and fully sync every planned run before batch analysis"
        )


def _expected(project, run_id):
    result = find_job(project, run_id)
    if result is None:
        raise ValueError(f"unknown remote run {run_id}")
    return result


def _observe(project, row, call, run_id, ordinal):
    try:
        return _observe_run(project, row, call, run_id, ordinal)
    except ValueError:
        _update(
            project,
            "UPDATE jobs SET connection='ERROR',updated=? WHERE id=?",
            (execution._now(), run_id),
        )
        raise


def _observe_run(project, row, call, run_id, ordinal):
    key = {"run_id": run_id, "snapshot": row["snapshot"]}
    reply = call("status", key)
    run = reply.get("run", {})
    config = json.loads(row["manifest"])["configs"][ordinal]
    if (
        reply.get("snapshot") != row["snapshot"]
        or _dump(run.get("config")) != _dump(config)
        or run.get("id") != run_id
        or run.get("seed") != config["seed"]
        or run.get("batch_id") != row["id"]
        or run.get("state") not in TERMINAL | {"QUEUED", "RUNNING"}
    ):
        raise ValueError("remote identity, configuration or lifecycle mismatch")
    with _db(project) as db:
        prev = db.execute(
            "SELECT observed,sync FROM jobs WHERE id=?", (run_id,)
        ).fetchone()
    before = json.loads(prev["observed"] or "{}")
    attempts = run.get("attempts")
    if not isinstance(attempts, list) or any(
        a.get("number") != i
        or not isinstance(a.get("admission"), str)
        or not re.fullmatch("[0-9a-f]{64}", a["admission"])
        for i, a in enumerate(attempts, 1)
    ):
        raise ValueError("remote attempts lack contiguous, attributable admissions")
    prior = before.get("attempts", [])
    if len(attempts) < len(prior) or any(
        a["admission"] != b["admission"] or a["state"] in TERMINAL and a != b
        for a, b in zip(prior, attempts)
    ):
        raise ValueError("remote admission history diverged from prior observations")
    if before.get("state") in TERMINAL and (
        before["state"] != run["state"] or prior != attempts
    ):
        raise ValueError("observed terminal remote history changed")
    run["progress"] = reply.get("progress")
    run["details"] = reply.get("details", {})
    run["observed_at"] = execution._now()
    _update(
        project,
        "UPDATE jobs SET observed=?,connection='REACHABLE',updated=? WHERE id=?",
        (_dump(run), execution._now(), run_id),
    )
    return key, run, config


def status(project, run_id):
    batch, ordinal = _expected(project, run_id)
    if _batch(project, batch)["phase"] in ("PREPARED", "ABORTED"):
        return next(j for j in list_jobs(project, batch) if j["id"] == run_id)
    with _using(project, batch, run_id=run_id) as (row, call):
        _observe(project, row, call, run_id, ordinal)
    return next(j for j in list_jobs(project, batch) if j["id"] == run_id)


def cancel(project, run_id):
    batch, ordinal = _expected(project, run_id)
    if _batch(project, batch)["backend"] == "modal":
        raise ValueError(
            f"Modal cancellation affects the entire batch; review cloud modal cancel {batch}"
        )
    with _lock(project, batch):
        if _batch(project, batch)["phase"] in ("PREPARED", "ABORTED"):
            raise ValueError(
                "batch is staged locally; cancel the staged batch with remote abort-staged BATCH"
            )
        _update(project, "UPDATE jobs SET cancel=1 WHERE id=?", (run_id,))
    with _using(project, batch, run_id=run_id) as (row, call):
        if row["phase"] == "PREPARED":
            raise ValueError(
                "batch is staged locally; cancellation intent recorded; this batch cannot be dispatched"
            )
        key, run, _ = _observe(project, row, call, run_id, ordinal)
        if run["state"] not in TERMINAL:
            call("cancel", key)
        _observe(project, row, call, run_id, ordinal)
    return next(j for j in list_jobs(project, batch) if j["id"] == run_id)


def sync(project, run_id, *, selection=None, attempt=None):
    from . import remote_evidence

    batch, ordinal = _expected(project, run_id)
    with _using(project, batch, run_id=run_id) as (row, call):
        key, run, config = _observe(project, row, call, run_id, ordinal)
        records = run["attempts"]
        if attempt is not None:
            if not selection:
                raise ValueError("select files to retrieve a particular attempt")
            records = [a for a in records if a["number"] == attempt]
            if not records:
                raise ValueError("unknown attempt")
        elif selection:
            records = records[-1:]
        if not selection and run["state"] not in TERMINAL:
            raise ValueError("full sync requires a terminal remote run")
        descriptors = [
            call("manifest", {**key, "attempt": a["number"]}) for a in records
        ]

        def fetch(number, path, destination):
            call(
                "get", {**key, "attempt": number, "path": path}, destination=destination
            )

        if row["backend"] == "modal":
            from .modal_backend import expected_runtime

            runtime = expected_runtime(project, row)
        else:
            runtime = None
        try:
            outcome = remote_evidence.sync(
                project,
                run_id=run_id,
                batch_id=batch,
                config=config,
                snapshot=row["snapshot"],
                run=run,
                descriptors=descriptors,
                fetch=fetch,
                selection=selection,
                expected_runtime=runtime,
            )
        except ValueError:
            if not selection:
                _update(
                    project,
                    "UPDATE jobs SET sync='INTEGRITY_ERROR' WHERE id=?",
                    (run_id,),
                )
            raise
        if not selection:
            _update(project, "UPDATE jobs SET sync='VERIFIED' WHERE id=?", (run_id,))
        return outcome


def logs(project, run_id, *, stream="stdout", attempt=None, offset=0):
    batch, ordinal = _expected(project, run_id)
    with _using(project, batch, run_id=run_id) as (row, call):
        key, run, _ = _observe(project, row, call, run_id, ordinal)
        if not run["attempts"]:
            return {
                "text": "",
                "next_offset": 0,
                "finished": run["state"] in TERMINAL,
                "attempt": None,
            }
        number = attempt if attempt is not None else run["attempts"][-1]["number"]
        record = next((a for a in run["attempts"] if a["number"] == number), None)
        if record is None:
            raise ValueError("unknown remote log attempt")
        chunk = call(
            "logs",
            {**key, "attempt": number, "filename": stream + ".log", "offset": offset},
        )
        chunk["finished"] = record["state"] in TERMINAL
        return chunk


def recover(project, batch):
    row = _batch(project, batch)
    if row["backend"] == "modal":
        from . import modal_control

        return modal_control.reconcile(project, batch)
    if row["phase"] in ("PREPARED", "ABORTED"):
        raise ValueError(
            "staged batch has never been sent; use remote dispatch explicitly"
        )
    jobs = list_jobs(project, batch)
    cancellation_pending = any(j["cancel_requested"] for j in jobs)
    if row["phase"] == "SUBMITTING" and not cancellation_pending:
        send(project, batch)
    for job in sorted(jobs, key=lambda j: not j["cancel_requested"]):
        if job["cancel_requested"]:
            cancel(project, job["id"])
        else:
            with _using(project, batch, run_id=job["id"]) as (row, call):
                key, run, _ = _observe(project, row, call, job["id"], job["ordinal"])
                if run["state"] not in TERMINAL and not cancellation_pending:
                    bounds = _financial_window(project, row, [j["id"] for j in jobs])
                    call("recover", {**key, **bounds})
    if row["phase"] == "SUBMITTING" and cancellation_pending:
        _update(project, "UPDATE batches SET phase='ACCEPTED' WHERE id=?", (batch,))
    return {"batch_id": batch, "runs": list_jobs(project, batch)}


def abort_staged(project, batch):
    if _batch(project, batch)["backend"] == "modal":
        raise ValueError(
            "an unapproved Modal plan is inert; use cloud modal to manage an authorized Sandbox"
        )
    with _lock(project, batch), _db(project) as db:
        changed = db.execute(
            "UPDATE batches SET phase='ABORTED' WHERE id=? AND phase='PREPARED'",
            (batch,),
        ).rowcount
        if not changed:
            raise ValueError("only a never-dispatched batch can be aborted locally")
    return {"batch_id": batch, "phase": "ABORTED"}
