"""Transfer remote attempt records into a local project, preserving the original receipt."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import tempfile
from pathlib import Path

from . import execution, snapshots, tracking

TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED", "INTERRUPTED"}
SIDECARS = {
    "environment.json",
    "metrics.jsonl",
    "outputs.json",
    "metadata.json",
    "progress.json",
    "stdout.log",
    "stderr.log",
    "verified.json",
}
_RUN_FIELDS = (
    "id",
    "batch_id",
    "name",
    "seed",
    "parent_run",
    "config",
    "digest",
    "state",
    "created_at",
    "finished_at",
    "error",
    "retries_left",
    "cancel_requested",
    "resume",
)
_ATTEMPT_FIELDS = (
    "run_id",
    "number",
    "state",
    "started_at",
    "finished_at",
    "duration",
    "exit_code",
    "error",
    "resources",
    "resume",
    "worker_pid",
    "worker_identity",
    "child_pid",
    "child_identity",
)


def _identifier(value: str) -> str:
    if type(value) is not str or not re.fullmatch(r"[a-f0-9]{32}", value):
        raise ValueError("invalid remote run or batch identifier")
    return value


def _output_path(name: str) -> str:
    tracking.safe_name(name)
    if name not in SIDECARS and not (
        "/" in name and name.split("/", 1)[0] in tracking.OUTPUT_KINDS.values()
    ):
        raise ValueError("unexpected path in remote attempt evidence")
    return name


def _record(path: Path, label: str) -> dict:
    with tracking._plain_reader(path) as src:
        return dict(
            path=label,
            size=os.fstat(src.fileno()).st_size,
            sha256=hashlib.file_digest(src, "sha256").hexdigest(),
        )


def _check_environment(
    folder: Path, row: dict, snapshot: str, *, required: bool, expected_runtime=None
) -> None:
    env = tracking.read_environment(folder, verified=row["state"] == "SUCCEEDED")
    if env is None and not required:
        return
    if not env or env.get("remote_snapshot") != snapshot:
        raise ValueError("remote launch environment does not match expected snapshot")
    if expected_runtime is not None and env.get("modal_runtime") != expected_runtime:
        raise ValueError(
            "launch environment differs from the authorized Modal Sandbox and image"
        )
    if env.get("resources") != row["resources"]:
        raise ValueError("remote allocation differs from its launch environment")


def _source_attempt(project: Path, run_id: str, attempt: int, snapshot: str):
    _identifier(run_id)
    snapshots.validate_digest(snapshot)
    run = execution.inspect_run(project, run_id)
    if type(attempt) is not int or attempt < 1:
        raise ValueError("invalid remote attempt number")
    row = next((a for a in run["attempts"] if a["number"] == attempt), None)
    if not row or row["state"] not in TERMINAL:
        raise ValueError("remote attempt must be terminal before retrieval")
    folder = execution._attempt_dir(project, run_id, attempt)
    success = row["state"] == "SUCCEEDED"
    return run, row, folder, success


def open_evidence_file(
    project: Path, run_id: str, attempt: int, snapshot: str, path: str
):
    """Stream one allowlisted file. The recipient validates bytes against describe()."""
    _output_path(path)
    _, row, folder, success = _source_attempt(project, run_id, attempt, snapshot)
    records = tracking.inventory(folder, verified=success, require_owner=True)
    _check_environment(folder, row, snapshot, required=success or bool(records))
    registered = {r["path"]: r["sha256"] for r in records}
    expected = registered.get(path)
    if path not in SIDECARS and expected is None:
        raise ValueError("unregistered remote output")
    if success:
        receipt = tracking._receipt(folder, required=True)
        if path in {"environment.json", "metadata.json", "progress.json"}:
            if path not in receipt["sidecars"]:
                raise ValueError("sidecar absent from successful receipt")
            expected = receipt["sidecars"][path]
        elif path == "metrics.jsonl":
            expected = receipt["metrics_sha256"]
        elif path in ("stdout.log", "stderr.log"):
            expected = receipt["logs"][path]
    stream = tracking._plain_reader(tracking.owned_path(folder, path))
    try:
        if expected is not None:
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                raise ValueError("requested file differs from its recorded checksum")
            stream.seek(0)
        return stream
    except BaseException:
        stream.close()
        raise


def describe(project: Path, run_id: str, attempt: int, snapshot: str) -> dict:
    """Host-side allowlist of attributable files. Return checksums computed from source bytes."""
    run, row, folder, success = _source_attempt(project, run_id, attempt, snapshot)
    if success:
        tracking.verify_outputs(folder, run["config"])
    records = tracking.inventory(folder, verified=success, require_owner=True)
    if not success:
        registered = {r["path"] for r in records}
        for dirname in tracking.OUTPUT_KINDS.values():
            root = tracking.owned_path(folder, dirname)
            if root.exists() and not root.is_dir():
                raise ValueError("invalid remote output directory")
            for path in root.rglob("*"):
                if path.is_symlink() or (
                    not path.is_dir()
                    and path.relative_to(folder).as_posix() not in registered
                ):
                    raise ValueError(
                        "unregistered output in failed remote attempt; preserve and inspect host evidence"
                    )
    _check_environment(folder, row, snapshot, required=success or bool(records))
    files = []
    for name in sorted(SIDECARS):
        try:
            files.append(_record(folder / name, name))
        except FileNotFoundError:
            pass
    for record in records:
        # Verify stored output bytes, including checkpoints on interrupted attempts.
        tracking._verify_record(folder, record)
        files.append({k: record[k] for k in ("path", "size", "sha256")})
    return dict(
        run_id=run_id,
        batch_id=run["batch_id"],
        attempt=attempt,
        snapshot=snapshot,
        admission=execution.attempt_binding(project, run_id, attempt),
        state=row["state"],
        config_sha256=run["digest"],
        files=files,
    )


def _config_text(config: dict) -> str:
    return json.dumps(config, allow_nan=False, sort_keys=True, indent=2) + "\n"


def _admission(row: dict) -> str:
    values = [
        row[k]
        for k in ("run_id", "number", "started_at", "worker_pid", "worker_identity")
    ]
    return hashlib.sha256(snapshots.canonical(values)).hexdigest()


def _validate(run, run_id, batch_id, config, snapshot, descriptors, *, full):
    _identifier(run_id)
    _identifier(batch_id)
    snapshots.validate_digest(snapshot)
    body = _config_text(config)
    expected_config = hashlib.sha256(body.encode()).hexdigest()
    if (
        run["id"] != run_id
        or run["batch_id"] != batch_id
        or run["digest"] != expected_config
        or _config_text(run["config"]) != body
        or run["seed"] != config["seed"]
        or run["name"] != config["name"]
    ):
        raise ValueError("remote run/config attribution mismatch")
    rows = run["attempts"]
    if type(rows) is not list:
        raise ValueError("invalid remote attempt history")
    if full and (
        run["state"] not in TERMINAL
        or not run["finished_at"]
        or (not rows and run["state"] != "CANCELLED")
        or (rows and rows[-1]["state"] != run["state"])
    ):
        raise ValueError("full import requires a terminal remote run")
    by_attempt = {}
    for number, row in enumerate(rows, start=1):
        if (
            row["run_id"] != run_id
            or type(row["number"]) is not int
            or row["number"] != number
        ):
            raise ValueError("noncontiguous or misattributed remote attempt")
        if full and row["state"] not in TERMINAL:
            raise ValueError("active attempt in terminal remote run")
        if row["state"] == "SUCCEEDED" and (
            row["exit_code"] != 0 or row["error"] is not None
        ):
            raise ValueError("remote success conflicts with recorded process outcome")
        if row.get("admission") != _admission(row):
            raise ValueError("remote admission identity mismatch")
        if row["state"] in TERMINAL:
            by_attempt[number] = row
    seen = set()
    for descriptor in descriptors:
        n = descriptor["attempt"]
        if type(n) is not int or n not in by_attempt or n in seen:
            raise ValueError("unexpected or repeated remote attempt descriptor")
        row = by_attempt[n]
        expected = dict(
            run_id=run_id,
            batch_id=batch_id,
            config_sha256=expected_config,
            snapshot=snapshot,
            state=row["state"],
            admission=row["admission"],
        )
        if any(descriptor.get(k) != v for k, v in expected.items()):
            raise ValueError("remote descriptor attribution mismatch")
        paths = set()
        for item in descriptor["files"]:
            if (
                set(item) != {"path", "size", "sha256"}
                or type(item["size"]) is not int
                or item["size"] < 0
            ):
                raise ValueError("invalid remote file description")
            name = _output_path(item["path"])
            snapshots.validate_digest(item["sha256"])
            if name in paths:
                raise ValueError("duplicate remote evidence pathname")
            paths.add(name)
        if (
            row["state"] == "SUCCEEDED"
            and not {"verified.json", "environment.json", "stdout.log", "stderr.log"}
            <= paths
        ):
            raise ValueError("incomplete evidence for a successful remote attempt")
        seen.add(n)
    if full and seen != set(by_attempt):
        raise ValueError("missing remote attempt history")
    return body


def _insert(db, table, fields, row):
    # Table/column names come exclusively from the constants above.
    sql = f"INSERT INTO {table}({','.join(fields)}) VALUES({','.join('?' for _ in fields)})"
    db.execute(sql, tuple(row[k] for k in fields))


def _attempt_row(row):
    return {
        **row,
        "resources": json.dumps(row["resources"], sort_keys=True, allow_nan=False),
    }


def _cached(cache: Path, item: dict, fetch, attempt: int) -> Path:
    path = cache / item["sha256"]
    if path.exists() or path.is_symlink():
        snapshots.check_bytes(path, item["sha256"], item["size"])
        return path
    with tempfile.NamedTemporaryFile(dir=cache, delete=False) as out:
        temp = Path(out.name)
    try:
        fetch(attempt, item["path"], temp)
        snapshots.check_bytes(temp, item["sha256"], item["size"])
        with tracking._plain_reader(temp) as stream:
            os.fchmod(stream.fileno(), 0o400)
            os.fsync(stream.fileno())
        try:
            os.link(temp, path)
        except FileExistsError:
            snapshots.check_bytes(path, item["sha256"], item["size"])
        tracking._fsync_dir(cache)
        return path
    finally:
        temp.unlink(missing_ok=True)


def _copy(src: Path, dst: Path):
    dst.parent.mkdir(parents=True, exist_ok=True)
    with tracking._plain_reader(src) as stream, dst.open("xb") as out:
        shutil.copyfileobj(stream, out, length=1024 * 1024)
        out.flush()
        os.fsync(out.fileno())


def _same_tree(source: Path, stored: Path):
    snapshots.safe_root(stored)
    expected = {p.relative_to(source) for p in source.rglob("*")}
    if expected != {p.relative_to(stored) for p in stored.rglob("*")}:
        raise ValueError("local remote evidence history differs from incoming attempt")
    for rel in expected:
        existing = stored / rel
        if (source / rel).is_dir():
            if existing.is_symlink() or not existing.is_dir():
                raise ValueError("unsafe existing remote evidence directory")
        else:
            observed = _record(source / rel, str(rel))
            snapshots.check_bytes(existing, observed["sha256"], observed["size"])


def _fingerprint(run, snapshot, descriptors):
    history = [
        snapshots.digest(
            {"row": {k: a[k] for k in _ATTEMPT_FIELDS}, "files": d["files"]}
        )
        for a, d in zip(run["attempts"], descriptors, strict=True)
    ]
    descriptor_sha = snapshots.digest(
        {
            "history": history,
            "snapshot": snapshot,
            "run": {k: run[k] for k in _RUN_FIELDS},
        }
    )
    return history, descriptor_sha


def verify_import(project: Path, run_id: str) -> dict:
    """Rehash locally imported terminal evidence, including all earlier failed attempts."""
    _identifier(run_id)
    run = execution.inspect_run(project, run_id)
    with execution._connection(project) as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='remote_imports' AND type='table'"
        ).fetchone():
            raise ValueError("missing remote import records")
        marker = db.execute(
            "SELECT * FROM remote_imports WHERE run_id=?", (run_id,)
        ).fetchone()
        if marker is None:
            raise ValueError("remote run has not been fully imported")
        expected = [
            r[0]
            for r in db.execute(
                "SELECT digest FROM remote_import_attempts WHERE run_id=? ORDER BY number",
                (run_id,),
            )
        ]
    if run["state"] not in TERMINAL:
        raise ValueError("remote import is no longer terminal")
    descriptors = [
        describe(project, run_id, a["number"], marker["snapshot"])
        for a in run["attempts"]
    ]
    history, fingerprint = _fingerprint(run, marker["snapshot"], descriptors)
    if expected != history or marker["descriptor_sha256"] != fingerprint:
        raise ValueError("imported remote evidence has changed since transfer")
    return {
        "run_id": run_id,
        "snapshot": marker["snapshot"],
        "verified": True,
        "state": run["state"],
        "admissions": [d["admission"] for d in descriptors],
    }


def _publish(project, stage, run, body, snapshot, descriptors):
    """Expose only terminal rows after all corresponding durable files are in place."""
    run_id = run["id"]
    local = execution._base(project) / "runs" / run_id
    source = execution._base(stage) / "runs" / run_id
    history, descriptor_sha = _fingerprint(run, snapshot, descriptors)
    with execution._connection(project, write=True) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS remote_imports(run_id TEXT PRIMARY KEY, snapshot TEXT NOT NULL, descriptor_sha256 TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS remote_import_attempts(run_id TEXT, number INTEGER, digest TEXT NOT NULL, PRIMARY KEY(run_id,number))"
        )
        old = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        marker = db.execute(
            "SELECT * FROM remote_imports WHERE run_id=?", (run_id,)
        ).fetchone()
        if bool(old) != bool(marker) or (marker and marker["snapshot"] != snapshot):
            raise ValueError("local run ID collision or remote snapshot changed")
        if old:
            if old["batch_id"] != run["batch_id"] or old["config"] != body:
                raise ValueError("imported run identity changed")
            previous = [
                r[0]
                for r in db.execute(
                    "SELECT digest FROM remote_import_attempts WHERE run_id=? ORDER BY number",
                    (run_id,),
                )
            ]
            # Recheck the live local admission rows as well as the saved digest
            # index. An intact directory is insufficient after a mixed DB restore.
            actual = {**dict(old), "config": execution._config(old, project)}
            actual["attempts"] = []
            for local_row in db.execute(
                "SELECT * FROM attempts WHERE run_id=? ORDER BY number", (run_id,)
            ):
                actual["attempts"].append(
                    {**dict(local_row), "resources": json.loads(local_row["resources"])}
                )
            if len(actual["attempts"]) != len(previous) or len(previous) > len(
                descriptors
            ):
                raise ValueError("previously imported remote history is inconsistent")
            local_history, local_fingerprint = _fingerprint(
                actual, snapshot, descriptors[: len(previous)]
            )
            if (
                previous != local_history
                or local_fingerprint != marker["descriptor_sha256"]
            ):
                raise ValueError(
                    "imported admission or terminal record differs from recorded history"
                )
            if previous != history[: len(previous)]:
                raise ValueError("remote attempt history changed after synchronization")
            if (
                len(previous) == len(history)
                and marker["descriptor_sha256"] != descriptor_sha
            ):
                raise ValueError("remote terminal record changed after synchronization")
            if old["state"] == "SUCCEEDED" and len(previous) != len(history):
                raise ValueError("remote success followed by unexpected attempts")
        else:
            previous = []
        if not local.exists():
            source.rename(local)
            tracking._fsync_dir(local.parent)
        else:
            snapshots.safe_root(local)
            snapshots.check_bytes(
                local / "config.json", run["digest"], len(body.encode())
            )
            attempts_dir = snapshots.safe_root(local / "attempts")
            attempts_dir.mkdir(exist_ok=True)
            names = {str(a["number"]) for a in run["attempts"]}
            if set(p.name for p in attempts_dir.iterdir()) - names:
                raise ValueError("unexpected local attempt directories")
            for n in range(1, len(history) + 1):
                dest = attempts_dir / str(n)
                incoming = source / "attempts" / str(n)
                if dest.exists():
                    _same_tree(incoming, dest)
                elif n <= len(previous):
                    raise ValueError("previously imported attempt directory is missing")
                else:
                    incoming.rename(dest)
            tracking._fsync_dir(attempts_dir)
            tracking._fsync_dir(local)
        if not old:
            _insert(db, "runs", _RUN_FIELDS, {**run, "config": body})
        elif len(previous) != len(history):
            # All three legal lifecycle updates are hidden inside this transaction.
            db.execute("UPDATE runs SET state='QUEUED' WHERE id=?", (run_id,))
            db.execute("UPDATE runs SET state='RUNNING' WHERE id=?", (run_id,))
            db.execute(
                "UPDATE runs SET state=?,finished_at=?,error=?,retries_left=?,cancel_requested=?,resume=? WHERE id=?",
                (
                    run["state"],
                    run["finished_at"],
                    run["error"],
                    run["retries_left"],
                    run["cancel_requested"],
                    run["resume"],
                    run_id,
                ),
            )
        for idx in range(len(previous), len(history)):
            _insert(db, "attempts", _ATTEMPT_FIELDS, _attempt_row(run["attempts"][idx]))
            db.execute(
                "INSERT INTO remote_import_attempts VALUES(?,?,?)",
                (run_id, idx + 1, history[idx]),
            )
        db.execute(
            "INSERT OR REPLACE INTO remote_imports VALUES(?,?,?)",
            (run_id, snapshot, descriptor_sha),
        )


def sync(
    project: Path,
    *,
    run_id: str,
    batch_id: str,
    config: dict,
    snapshot: str,
    run: dict,
    descriptors: list[dict],
    fetch,
    selection=None,
    expected_runtime=None,
) -> dict:
    """Authenticate transfers against the expected run and localize evidence atomically.

    fetch(attempt_number, relative_path, destination_path) streams to an empty file.
    selection uses attempt-relative artifacts/... and checkpoints/... paths.
    """
    full = selection is None
    if not full and (not isinstance(selection, (list, tuple)) or not selection):
        raise ValueError("select one or more registered remote output paths")
    selected = set() if full else {_output_path(p) for p in selection}
    if selected & SIDECARS:
        raise ValueError("select registered artifacts or checkpoints")
    descriptors = sorted(descriptors, key=lambda d: d["attempt"])
    body = _validate(run, run_id, batch_id, config, snapshot, descriptors, full=full)
    remote = snapshots.safe_root(execution._base(project) / "remote")
    cache = snapshots.safe_root(remote / "evidence-blobs")
    cache.mkdir(parents=True, mode=0o700, exist_ok=True)
    lock = remote / (run_id + ".lock")
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with (
        os.fdopen(fd, "rb") as stream,
        tempfile.TemporaryDirectory(dir=remote, prefix=".verify-") as tmp,
    ):
        fcntl.flock(stream, fcntl.LOCK_EX)
        stage = Path(tmp)
        execution.initialize(stage)
        base = execution._base(stage) / "runs" / run_id
        base.mkdir()
        execution._persist_config(base / "config.json", body.encode())
        with execution._connection(stage, write=True) as db:
            # A parent in another batch need not exist in this isolated verification tree.
            _insert(
                db, "runs", _RUN_FIELDS, {**run, "config": body, "parent_run": None}
            )
            for row in run["attempts"]:
                _insert(db, "attempts", _ATTEMPT_FIELDS, _attempt_row(row))
        found = set()
        outputs = []
        for d in descriptors:
            n = d["attempt"]
            row = run["attempts"][n - 1]
            folder = base / "attempts" / str(n)
            folder.mkdir(parents=True)
            chosen = set()
            for item in d["files"]:
                path = item["path"]
                if not full and path not in selected | {
                    "outputs.json",
                    "verified.json",
                    "environment.json",
                }:
                    continue
                chosen.add(path)
                _copy(_cached(cache, item, fetch, n), folder / path)
            succeeded = row["state"] == "SUCCEEDED"
            inventory = tracking.inventory(
                folder, verified=succeeded, require_owner=True
            )
            registered = {r["path"] for r in inventory}
            if chosen - SIDECARS - registered:
                raise ValueError("unregistered remote output in transfer")
            _check_environment(
                folder,
                row,
                snapshot,
                required=succeeded or bool(inventory),
                expected_runtime=expected_runtime,
            )
            if full and succeeded:
                tracking.verify_outputs(folder, config)
            for record in inventory:
                if full or record["path"] in selected:
                    checked = tracking._verify_record(folder, record)
                    if record["path"] in selected:
                        found.add(record["path"])
                        outputs.append((n, record, checked))
        if not full:
            if found != selected:
                raise ValueError(
                    f"unavailable registered outputs: {sorted(selected - found)}"
                )
            paths = []
            for n, record, checked in outputs:
                root = snapshots.safe_root(remote / "selected" / run_id / str(n))
                root.mkdir(parents=True, exist_ok=True)
                dest = tracking.owned_path(root, record["path"])
                dest.parent.mkdir(parents=True, exist_ok=True)
                try:
                    os.link(checked, dest)
                except FileExistsError:
                    snapshots.check_bytes(dest, record["sha256"], record["size"])
                tracking._fsync_dir(dest.parent)
                paths.append(str(dest))
            return {"run_id": run_id, "scope": "selected", "paths": paths}
        for path, _, _ in os.walk(base, topdown=False):
            tracking._fsync_dir(Path(path))
        execution.initialize(project)
        _publish(project, stage, run, body, snapshot, descriptors)
        return {"run_id": run_id, "scope": "complete", "state": run["state"]}
