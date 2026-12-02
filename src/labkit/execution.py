"""Transactional local queue. A supervisor owns each admitted attempt."""

from __future__ import annotations

import hashlib
import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
import uuid
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from . import resources

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs(
    id TEXT PRIMARY KEY, batch_id TEXT NOT NULL, name TEXT NOT NULL, seed INTEGER NOT NULL,
    parent_run TEXT REFERENCES runs(id), config TEXT NOT NULL, digest TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('QUEUED','RUNNING','FAILED','INTERRUPTED','CANCELLED','SUCCEEDED')),
    created_at TEXT NOT NULL, finished_at TEXT, error TEXT, retries_left INTEGER NOT NULL,
    cancel_requested INTEGER NOT NULL DEFAULT 0, resume TEXT);
CREATE INDEX IF NOT EXISTS run_queue ON runs(state,batch_id);
CREATE TRIGGER IF NOT EXISTS transition BEFORE UPDATE OF state ON runs
WHEN NOT ((OLD.state='QUEUED' AND NEW.state IN ('RUNNING','CANCELLED'))
       OR (OLD.state='RUNNING' AND NEW.state IN ('QUEUED','FAILED','SUCCEEDED','CANCELLED','INTERRUPTED'))
       OR (OLD.state IN ('FAILED','INTERRUPTED','CANCELLED') AND NEW.state='QUEUED'))
BEGIN SELECT RAISE(ABORT,'invalid run lifecycle transition'); END;
CREATE TABLE IF NOT EXISTS attempts(
    run_id TEXT NOT NULL REFERENCES runs(id), number INTEGER NOT NULL,
    state TEXT NOT NULL, started_at TEXT NOT NULL, finished_at TEXT, duration REAL,
    exit_code INTEGER, error TEXT, resources TEXT NOT NULL, resume TEXT,
    worker_pid INTEGER NOT NULL, worker_identity TEXT NOT NULL,
    child_pid INTEGER, child_identity TEXT, PRIMARY KEY(run_id,number));
PRAGMA user_version=1;
"""
_STOPPED = {"FAILED", "CANCELLED", "INTERRUPTED"}
_VERSION = 1


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _base(project: Path) -> Path:
    return Path(project).resolve() / ".labkit"


def _database(project: Path) -> Path:
    base = _base(project)
    for path in (base, base / "runs", base / "queue.sqlite3"):
        if path.is_symlink():
            raise ValueError(f"Refusing symbolic link in queue storage: {path}")
    return base / "queue.sqlite3"


@contextmanager
def _connection(project: Path, *, write: bool = False) -> Iterator[sqlite3.Connection]:
    path = _database(project)
    if not path.is_file():
        raise ValueError("LabKit project is uninitialized; run labkit init")
    db = sqlite3.connect(
        path.as_uri() + "?mode=rw", uri=True, timeout=30, isolation_level=None
    )
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys=ON")
        if db.execute("PRAGMA user_version").fetchone()[0] != _VERSION:
            raise ValueError("Unsupported or damaged LabKit queue schema")
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db
        db.commit()
    finally:
        db.close()


def initialize(project: Path) -> None:
    dbpath = _database(project)
    (dbpath.parent / "runs").mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(dbpath, timeout=30)
    try:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, _VERSION):
            raise ValueError(f"Unsupported queue schema version {version}")
        if version == 0:
            db.executescript("BEGIN IMMEDIATE;\n" + _SCHEMA + "\nCOMMIT;")
    finally:
        db.close()


def _persist_config(path: Path, body: bytes) -> None:
    with path.open("xb") as file:
        file.write(body)
        os.fchmod(file.fileno(), 0o444)
        file.flush()
        os.fsync(file.fileno())
    # Publish directory entries before committing rows that point to them.
    for directory in (path.parent, path.parent.parent):
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def submit(
    project: Path,
    configs: Iterable[dict],
    *,
    parent_run: str | None = None,
    _remote: dict | None = None,
) -> str:
    """Atomically publish a batch; repeating submission intentionally creates new IDs."""
    from .config import ConfigError, plan

    batch = uuid.uuid4().hex if _remote is None else _remote["batch_id"]
    source = project if _remote is None else _remote["source"]
    rows = []
    batch_limit = None
    # Validate the entire incoming iterable before publishing files or queue rows.
    # This boundary also accepts resolved dictionaries reconstructed from JSON.
    for index, config in enumerate(configs):
        if not isinstance(config, dict) or "seed" not in config:
            raise ConfigError(
                f"resolved run {index} requires an object with a scalar seed"
            )
        if {"seeds", "sweep", "combinations"} & config.keys():
            raise ConfigError(
                f"resolved run {index} contains unexpanded experiment design fields"
            )
        design = {k: v for k, v in config.items() if k != "seed"}
        validated = next(plan({**design, "seeds": [config["seed"]]}, source).runs())
        if config.keys() != validated.keys() or config != validated:
            raise ConfigError(
                f"run {index} must be fully resolved; use plan(...).runs()"
            )
        limit = validated["resources"]["max_parallel"]
        if batch_limit is not None and batch_limit != limit:
            raise ConfigError(
                "all runs in a batch must agree on resources.max_parallel"
            )
        batch_limit = limit
        body = json.dumps(config, allow_nan=False, sort_keys=True, indent=2) + "\n"
        rows.append(
            (
                uuid.uuid4().hex if _remote is None else _remote["run_ids"][index],
                batch,
                config["name"],
                config["seed"],
                parent_run,
                body,
                hashlib.sha256(body.encode()).hexdigest(),
                "QUEUED",
                _now(),
                config["retries"],
            )
        )
    if not rows:
        raise ValueError("Cannot submit an empty batch")
    initialize(project)
    if parent_run is not None:
        with _connection(project) as db:
            _row(db, parent_run)
    if _remote is None:
        for row in rows:
            folder = _base(project) / "runs" / row[0]
            folder.mkdir(mode=0o700)
            _persist_config(folder / "config.json", row[5].encode())
    with _connection(project, write=True) as db:
        if _remote is not None:
            db.execute(
                "CREATE TABLE IF NOT EXISTS ssh_batches("
                "batch_id TEXT PRIMARY KEY, snapshot TEXT NOT NULL, "
                "manifest TEXT NOT NULL, jobs INTEGER NOT NULL, admit_before REAL)"
            )
            if "admit_before" not in {
                r[1] for r in db.execute("PRAGMA table_info(ssh_batches)")
            }:
                db.execute("ALTER TABLE ssh_batches ADD COLUMN admit_before REAL")
            prior = db.execute(
                "SELECT snapshot,jobs,admit_before FROM ssh_batches WHERE batch_id=?",
                (batch,),
            ).fetchone()
            present = db.execute(
                "SELECT id,digest FROM runs WHERE batch_id=? ORDER BY rowid", (batch,)
            ).fetchall()
            if prior is not None or present:
                if (
                    prior is None
                    or tuple(prior)
                    != (
                        _remote["snapshot"],
                        _remote["jobs"],
                        _remote.get("admit_before"),
                    )
                    or [tuple(r) for r in present] != [(r[0], r[6]) for r in rows]
                ):
                    raise ValueError(
                        "Remote batch ID is already bound to another request"
                    )
                return batch
            db.execute(
                "INSERT INTO ssh_batches(batch_id,snapshot,manifest,jobs,admit_before) VALUES (?,?,?,?,?)",
                (
                    batch,
                    _remote["snapshot"],
                    json.dumps(_remote["manifest"], sort_keys=True),
                    _remote["jobs"],
                    _remote.get("admit_before"),
                ),
            )
            for row in rows:
                if db.execute("SELECT 1 FROM runs WHERE id=?", (row[0],)).fetchone():
                    raise ValueError(
                        "Remote run ID already belongs to another submission"
                    )
                folder = _attempt_dir(project, row[0], 1).parents[1]
                folder.mkdir(mode=0o700, exist_ok=True)
                path = folder / "config.json"
                if path.exists():
                    # A dead submitter can leave an intact config before the DB commit.
                    from .tracking import _plain_reader

                    with _plain_reader(path) as stream:
                        if stream.read(len(row[5].encode()) + 1) != row[5].encode():
                            raise ValueError(
                                "Orphan run config conflicts with remote submission"
                            )
                else:
                    tmp = folder / (".config-" + uuid.uuid4().hex)
                    try:
                        _persist_config(tmp, row[5].encode())
                        os.link(tmp, path)
                        from .tracking import _fsync_dir

                        _fsync_dir(folder)
                    finally:
                        tmp.unlink(missing_ok=True)
        db.executemany(
            "INSERT INTO runs(id,batch_id,name,seed,parent_run,config,digest,state,"
            "created_at,retries_left) VALUES(?,?,?,?,?,?,?,?,?,?)",
            rows,
        )
    return batch


def _ssh_batch(db: sqlite3.Connection, batch: str):
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ssh_batches'"
    ).fetchone():
        return None
    return db.execute("SELECT * FROM ssh_batches WHERE batch_id=?", (batch,)).fetchone()


def _expire_remote_admissions(db: sqlite3.Connection) -> None:
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ssh_batches'"
    ).fetchone():
        db.execute(
            "UPDATE runs SET state='CANCELLED',finished_at=?,error=? WHERE state='QUEUED' "
            "AND batch_id IN (SELECT batch_id FROM ssh_batches WHERE admit_before<=?)",
            (_now(), "Remote admission authorization expired", time.time()),
        )


def _row(db: sqlite3.Connection, run_id: str) -> sqlite3.Row:
    row = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    if row is None:
        raise ValueError(f"Unknown run {run_id!r}")
    return row


def _config(row: sqlite3.Row, project: Path | None = None) -> dict:
    body = row["config"].encode()
    if hashlib.sha256(body).hexdigest() != row["digest"]:
        raise ValueError(f"Run {row['id']} stored configuration digest mismatch")
    config = json.loads(body)
    for field in ("name", "seed"):
        if row[field] != config[field]:
            raise ValueError(
                f"Run {row['id']} stored {field} differs from its frozen configuration"
            )
    if project is not None:
        from .tracking import _plain_reader

        folder = _attempt_dir(project, row["id"], 1).parents[1]
        with _plain_reader(folder / "config.json") as stream:
            if stream.read(len(body) + 1) != body:
                raise ValueError(
                    f"Run {row['id']} frozen config.json differs from its stored configuration"
                )
    return config


def _summary(row: sqlite3.Row) -> dict:
    item = dict(row)
    item.pop("config")
    config = _config(row)
    item["tags"] = config.get("tags", [])
    item["description"] = config.get("description", "")
    return item


def list_runs(project: Path, batch_id: str | None = None) -> list[dict]:
    with _connection(project) as db:
        sql = "SELECT * FROM runs"
        args = ()
        if batch_id is not None:
            sql += " WHERE batch_id=?"
            args = (batch_id,)
        return [_summary(r) for r in db.execute(sql + " ORDER BY rowid", args)]


def inspect_run(project: Path, run_id: str) -> dict:
    with _connection(project) as db:
        row = _row(db, run_id)
        item = _summary(row)
        item["config"] = _config(row, project)
        attempts = []
        for attempt in db.execute(
            "SELECT * FROM attempts WHERE run_id=? ORDER BY number", (run_id,)
        ):
            info = dict(attempt)
            info["resources"] = json.loads(info["resources"])
            attempts.append(info)
        item["attempts"] = attempts
        return item


def attempt_binding(project: Path, run_id: str, number: int) -> str:
    """Identify the durable admission in this queue, including the supervisor identity."""
    with _connection(project) as db:
        row = db.execute(
            "SELECT run_id, number, started_at, worker_pid, worker_identity "
            "FROM attempts WHERE run_id=? AND number=?",
            (run_id, number),
        ).fetchone()
    if row is None:
        raise ValueError(f"No recorded admission for run {run_id}, attempt {number}")
    fields = json.dumps(list(row), separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(fields.encode("ascii")).hexdigest()


def cancel(project: Path, run_id: str) -> None:
    with _connection(project, write=True) as db:
        row = _row(db, run_id)
        if row["state"] == "QUEUED":
            db.execute(
                "UPDATE runs SET state='CANCELLED',finished_at=?,error=? WHERE id=?",
                (_now(), "Cancelled before admission", run_id),
            )
        elif row["state"] == "RUNNING":
            db.execute("UPDATE runs SET cancel_requested=1 WHERE id=?", (run_id,))
        elif row["state"] != "CANCELLED":
            raise ValueError(f"Cannot cancel a {row['state']} run")


def _checkpoint(project: Path, run_id: str, number: int, name: str) -> Path:
    from .tracking import checkpoint_path

    return checkpoint_path(_attempt_dir(project, run_id, number), name)


def retry(project: Path, run_id: str, *, resume: str | None = None) -> None:
    info = inspect_run(project, run_id)
    if info["state"] not in _STOPPED:
        raise ValueError(f"Cannot retry a {info['state']} run")
    from .remote import record_origin

    if record_origin(project, info) != "local":
        raise ValueError("Remote attempts require a new explicit remote submission")
    reference = None
    if resume is not None:
        for attempt in reversed(info["attempts"]):
            try:
                _checkpoint(project, run_id, attempt["number"], resume)
            except FileNotFoundError:
                continue
            reference = json.dumps([attempt["number"], resume])
            break
        if reference is None:
            raise ValueError(f"No registered checkpoint named {resume!r}")
    with _connection(project, write=True) as db:
        # A concurrent retry/finish must not accidentally requeue a newer attempt.
        if (
            db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='remote_imports'"
            ).fetchone()
            and db.execute(
                "SELECT 1 FROM remote_imports WHERE run_id=?", (run_id,)
            ).fetchone()
        ):
            raise ValueError(
                "Imported remote attempts cannot be retried on the local queue"
            )
        row = _row(db, run_id)
        if _ssh_batch(db, row["batch_id"]) is not None:
            raise ValueError(
                "SSH-hosted attempts require a coordinated remote submission"
            )
        if row["state"] != info["state"] or row["finished_at"] != info["finished_at"]:
            raise ValueError("Run changed during retry; inspect current state")
        db.execute(
            "UPDATE runs SET state='QUEUED', error=NULL,finished_at=NULL,cancel_requested=0,"
            "resume=?,retries_left=? WHERE id=?",
            (reference, info["config"]["retries"], run_id),
        )


def _attempt_dir(project: Path, run_id: str, number: int) -> Path:
    base = _base(project) / "runs"
    path = base / run_id / "attempts" / str(number)
    if path.resolve() != path or not path.is_relative_to(base):
        raise ValueError(f"Unsafe attempt directory: {path}")
    return path


def _stat(pid: int) -> list[str] | None:
    try:
        return (
            Path(f"/proc/{pid}/stat")
            .read_text(errors="replace")
            .rsplit(")", 1)[1]
            .split()
        )
    except (FileNotFoundError, ProcessLookupError):
        return None


def _identity(pid: int) -> str:
    stat = _stat(pid)
    if stat is None:
        return ""
    try:
        namespace = os.stat(f"/proc/{pid}/ns/pid").st_ino
    except (FileNotFoundError, ProcessLookupError):
        return ""
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    return f"{boot}:{namespace}:{stat[19]}"


def _live(pid: int, identity: str) -> bool:
    if identity:
        boot, namespace, _ = identity.split(":")
        if boot == Path(
            "/proc/sys/kernel/random/boot_id"
        ).read_text().strip() and namespace != str(os.stat("/proc/self/ns/pid").st_ino):
            raise RuntimeError(
                "Active queue belongs to another PID namespace; recover on the launching host"
            )
    stat = _stat(pid)
    return bool(stat and stat[0] != "Z" and identity and _identity(pid) == identity)


def _session_members(sid: int) -> list[int]:
    """Living processes still attached to this attempt's POSIX session."""
    members = []
    for proc in Path("/proc").iterdir():
        if not proc.name.isdecimal():
            continue
        pid = int(proc.name)
        try:
            if os.getsid(pid) != sid:
                continue
        except ProcessLookupError:
            continue
        stat = _stat(pid)
        if stat and stat[0] != "Z" and int(stat[3]) == sid:
            members.append(pid)
    return members


def _stop_session(sid: int, identity: str) -> None:
    """Drain a controlled session, including helpers with independent process groups."""
    members = _session_members(sid)
    if not members:
        return
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    if boot != identity.partition(":")[0]:
        return
    if _identity(sid) != identity:
        raise RuntimeError(
            f"Cannot establish ownership of live process session {sid}; "
            "inspect it locally before manual cleanup and recovery"
        )
    for sig, grace in ((signal.SIGTERM, 1.0), (signal.SIGKILL, 2.0)):
        # PID file descriptors prevent a disappearing helper's signal from
        # hitting a newly created process that happens to inherit its PID.
        for pid in members:
            try:
                fd = os.pidfd_open(pid)
                try:
                    if os.getsid(pid) == sid:
                        signal.pidfd_send_signal(fd, sig)
                finally:
                    os.close(fd)
            except ProcessLookupError:
                continue
        deadline = time.monotonic() + grace
        while True:
            members = _session_members(sid)
            if not members:
                return
            if time.monotonic() >= deadline:
                break
            time.sleep(0.03)
    raise RuntimeError(
        f"Process session {sid} still has live members; reservation retained"
    )


def _finish(
    db: sqlite3.Connection,
    run_id: str,
    number: int,
    state: str,
    reason: str | None,
    code: int | None,
    duration: float | None = None,
) -> None:
    row = _row(db, run_id)
    attempt = db.execute(
        "SELECT * FROM attempts WHERE run_id=? AND number=?", (run_id, number)
    ).fetchone()
    if row["state"] != "RUNNING" or attempt is None or attempt["state"] != "RUNNING":
        raise RuntimeError("Attempt is no longer active")
    if row["cancel_requested"]:
        state, reason = "CANCELLED", "Cancellation requested"
    finished = _now()
    db.execute(
        "UPDATE attempts SET state=?,finished_at=?,duration=?,error=?,exit_code=? "
        "WHERE run_id=? AND number=?",
        (state, finished, duration, reason, code, run_id, number),
    )
    again = state == "FAILED" and row["retries_left"] > 0
    db.execute(
        "UPDATE runs SET state=?,finished_at=?,error=?,retries_left=retries_left-? WHERE id=?",
        (
            "QUEUED" if again else state,
            None if again else finished,
            reason,
            int(again),
            run_id,
        ),
    )


def recover(project: Path) -> list[str]:
    """Reconcile dead supervisors. Unknown completion is recorded as interrupted."""
    changed = []
    with _connection(project, write=True) as db:
        rows = db.execute("SELECT * FROM attempts WHERE state='RUNNING'").fetchall()
        for attempt in rows:
            if _live(attempt["worker_pid"], attempt["worker_identity"]):
                continue
            if attempt["child_pid"]:
                _stop_session(attempt["child_pid"], attempt["child_identity"])
            _finish(
                db,
                attempt["run_id"],
                attempt["number"],
                "INTERRUPTED",
                "Supervisor disappeared before committing a verified result",
                None,
            )
            changed.append(attempt["run_id"])
    return changed


def _python_environment() -> dict[str, str]:
    env = os.environ.copy()
    # Workers run even from an unpacked source tree. Make any inherited relative
    # search paths absolute before changing to the research working directory.
    paths = [str(Path(__file__).resolve().parents[1])]
    if env.get("PYTHONPATH"):
        paths.extend(
            str(Path(p).resolve()) for p in env["PYTHONPATH"].split(os.pathsep)
        )
    env["PYTHONPATH"] = os.pathsep.join(paths)
    return env


def _scope(
    batch_id: str | None, run_id: str | None, selected: str | None
) -> tuple[str, tuple]:
    clauses = []
    values = []
    for field, value in (("batch_id", batch_id), ("id", run_id)):
        if value is not None:
            clauses.append(" AND " + field + "=?")
            values.append(value)
    if selected is not None:
        clauses.append(" AND id IN (SELECT value FROM json_each(?))")
        values.append(selected)
    return "".join(clauses), tuple(values)


def _dispatch(
    project: Path,
    batch_id: str | None,
    run_id: str | None,
    jobs: int,
    selected: str | None = None,
) -> subprocess.Popen | None:
    with _connection(project, write=True) as db:
        _expire_remote_admissions(db)
        active = db.execute(
            "SELECT r.batch_id,a.resources FROM attempts a JOIN runs r ON r.id=a.run_id "
            "WHERE a.state='RUNNING'"
        ).fetchall()
        if len(active) >= jobs:
            return None
        sql = "SELECT id,batch_id,name,seed,config,digest,resume FROM runs WHERE state='QUEUED'"
        condition, params = _scope(batch_id, run_id, selected)
        sql += condition
        inventory = None
        discovery_error = None
        allocations = [json.loads(a["resources"]) for a in active]
        for row in db.execute(sql + " ORDER BY rowid", params):
            request = _config(row)["resources"]
            if (
                sum(a["batch_id"] == row["batch_id"] for a in active)
                >= request["max_parallel"]
            ):
                continue
            if request["gpus"] and inventory is None:
                try:
                    inventory = resources.discover()
                except resources.ResourceUnavailable as exc:
                    inventory, discovery_error = [], str(exc)
            try:
                assigned = resources.allocation(
                    request, inventory or [], allocations, discovery_error
                )
            except resources.ResourceUnavailable as exc:
                assigned = {"devices": [], "gpus": 0, "admission_error": str(exc)}
            if assigned is None:
                continue
            run_id = row["id"]
            number = db.execute(
                "SELECT COALESCE(MAX(number),0)+1 FROM attempts WHERE run_id=?",
                (run_id,),
            ).fetchone()[0]
            # The worker must acquire this SQLite write lock before it may execute.
            # If we die before COMMIT, it observes no assignment and exits.
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "labkit.worker",
                    str(project),
                    run_id,
                    str(number),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                env=_python_environment(),
            )
            db.execute(
                "INSERT INTO attempts(run_id,number,state,started_at,resources,resume,worker_pid,"
                "worker_identity) VALUES(?,?,'RUNNING',?,?,?,?,?)",
                (
                    run_id,
                    number,
                    _now(),
                    json.dumps(assigned),
                    row["resume"],
                    proc.pid,
                    _identity(proc.pid),
                ),
            )
            db.execute(
                "UPDATE runs SET state='RUNNING',error=NULL WHERE id=?", (run_id,)
            )
            return proc
    return None


def drain(
    project: Path,
    *,
    batch_id: str | None = None,
    run_id: str | None = None,
    jobs: int = 1,
    selected_ids: Iterable[str] | None = None,
) -> None:
    """Dispatch until the requested scope has no queued/running runs."""
    if isinstance(jobs, bool) or not isinstance(jobs, int) or jobs < 1:
        raise ValueError("jobs must be a positive integer")
    if batch_id is not None and run_id is not None:
        raise ValueError("Choose either a batch or a run to drain")
    project = Path(project).resolve()
    selected = None
    if selected_ids is not None:
        if isinstance(selected_ids, str):
            raise ValueError("selected_ids requires a collection of run identifiers")
        ids = set(selected_ids)
        if any(not isinstance(identifier, str) for identifier in ids):
            raise ValueError("run identifiers must be strings")
        if not ids:
            return
        selected = json.dumps(sorted(ids))
    condition, args = _scope(batch_id, run_id, selected)
    if condition:
        with _connection(project) as db:
            total = db.execute(
                "SELECT COUNT(*) FROM runs WHERE 1=1" + condition, args
            ).fetchone()[0]
            if not total or (selected is not None and total != len(ids)):
                raise ValueError(
                    "one or more selected runs or batches do not exist in this scope"
                )
    workers: list[subprocess.Popen] = []
    while True:
        workers = [p for p in workers if p.poll() is None]
        recover(project)
        proc = _dispatch(project, batch_id, run_id, jobs, selected)
        if proc is not None:
            workers.append(proc)
            continue
        with _connection(project) as db:
            sql = "SELECT 1 FROM runs WHERE state IN ('QUEUED','RUNNING')"
            sql += condition
            if db.execute(sql + " LIMIT 1", args).fetchone() is None:
                break
        time.sleep(0.08)
    for worker in workers:
        worker.wait()
