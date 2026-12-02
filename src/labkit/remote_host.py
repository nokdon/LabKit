"""One SSH request against a private, persistent LabKit host queue."""

from __future__ import annotations

import base64
import codecs
import fcntl
import importlib.metadata
import json
import math
import os
import platform
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import BinaryIO

from . import execution, resources, snapshots, tracking
from .ssh import _TRAILER

_MAX_CONTROL = 128 * 1024 * 1024


def _identifier(value, label, length=32):
    if (
        not isinstance(value, str)
        or re.fullmatch(r"[a-f0-9]{%d}" % length, value) is None
    ):
        raise ValueError(f"{label} must be {length} lowercase hex characters")
    return value


def _queue_id(root: Path, create: bool) -> str:
    if (
        not root.is_absolute()
        or root in (Path("/"), Path.home())
        or root != root.resolve()
    ):
        raise ValueError(
            "remote root requires a dedicated absolute path without symlinks"
        )
    if create:
        root.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError(
                "remote root must be owned by this user with private permissions (chmod 700)"
            )
        fcntl.flock(fd, fcntl.LOCK_EX)
        marker = root / ".labkit-host.json"
        if not marker.exists() and create:
            if any(root.iterdir()):
                raise ValueError(
                    "initialization requires an empty, dedicated remote root"
                )
            queue_id = uuid.uuid4().hex
            execution.initialize(root)
            with execution._connection(root, write=True) as db:
                db.execute("CREATE TABLE ssh_identity (id TEXT PRIMARY KEY NOT NULL)")
                db.execute("INSERT INTO ssh_identity VALUES (?)", (queue_id,))
            tracking.write_json(marker, {"queue_id": queue_id})
        data = tracking._read_json(marker, {})
        identity = _identifier(data.get("queue_id"), "remote queue identity")
        with execution._connection(root) as db:
            row = db.execute("SELECT id FROM ssh_identity").fetchall()
        if [r[0] for r in row] != [identity]:
            raise ValueError("remote database and queue marker identity differ")
        return identity
    finally:
        os.close(fd)


def _check_deadline(value):
    if value is not None:
        if (
            type(value) not in (int, float)
            or value > sys.float_info.max
            or value < -sys.float_info.max
            or not math.isfinite(value)
            or value <= time.time()
        ):
            raise ValueError(
                "remote admission authorization deadline is invalid or expired"
            )


def _start_drainer(root: Path, batch_id: str) -> None:
    with execution._connection(root, write=True) as db:
        execution._expire_remote_admissions(db)
        limit = execution._ssh_batch(db, batch_id)["admit_before"]
    _check_deadline(limit)
    subprocess.Popen(
        [
            sys.executable,
            "-I",
            "-m",
            "labkit.remote_host",
            "drain",
            str(root),
            batch_id,
        ],
        start_new_session=True,
        cwd=root,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _drain(root: Path, batch_id: str) -> None:
    _identifier(batch_id, "batch_id")
    # Competing recovery calls may start multiple helpers. Only one owns this
    # flock; supervisor identities and admission remain durable in the host DB.
    lock = execution._base(root) / ("drain-" + batch_id + ".lock")
    fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        with execution._connection(root) as db:
            row = execution._ssh_batch(db, batch_id)
            if row is None:
                raise ValueError("unknown SSH batch")
        execution.drain(root, batch_id=batch_id, jobs=row["jobs"])
    finally:
        os.close(fd)


def _status(root: Path, run_id: str, snapshot: str) -> dict:
    run = execution.inspect_run(root, run_id)
    with execution._connection(root) as db:
        row = execution._ssh_batch(db, run["batch_id"])
        if row is None or row["snapshot"] != snapshot:
            raise ValueError("run and snapshot binding mismatch")
    if (
        run["state"] == "QUEUED"
        and row["admit_before"] is not None
        and time.time() >= row["admit_before"]
    ):
        # A host may reboot between committing a batch and starting its drainer.
        with execution._connection(root, write=True) as db:
            execution._expire_remote_admissions(db)
        run = execution.inspect_run(root, run_id)
    for attempt in run["attempts"]:
        attempt["admission"] = execution.attempt_binding(
            root, run_id, attempt["number"]
        )
    progress = None
    diagnostics_error = None
    if run["attempts"]:
        latest = run["attempts"][-1]
        folder = execution._attempt_dir(root, run_id, latest["number"])
        try:
            progress = tracking.read_sidecar(
                folder, "progress.json", verified=latest["state"] == "SUCCEEDED"
            )
        except (ValueError, OSError, RecursionError) as exc:
            # Damaged observational files must not prevent cancellation through
            # the durable host queue. Full evidence retrieval still fails closed.
            diagnostics_error = f"Cannot read progress.json ({type(exc).__name__})"
    return {
        "run": run,
        "snapshot": snapshot,
        "progress": progress,
        "diagnostics_error": diagnostics_error,
    }


def _logs(root: Path, run: dict, payload: dict) -> dict:
    filename = payload.get("filename", "stdout.log")
    offset = payload.get("offset", 0)
    if (
        filename not in ("stdout.log", "stderr.log")
        or type(offset) is not int
        or offset < 0
    ):
        raise ValueError("invalid log name or byte offset")
    if not run["attempts"]:
        return {"text": "", "offset": offset, "next_offset": offset, "attempt": None}
    number = payload.get("attempt", run["attempts"][-1]["number"])
    attempt = next((a for a in run["attempts"] if a["number"] == number), None)
    if type(number) is not int or attempt is None:
        raise ValueError("unknown log attempt")
    folder = execution._attempt_dir(root, run["id"], number)
    data = b""
    at_end = True
    try:
        with tracking.open_log(
            folder, filename, verified=attempt["state"] == "SUCCEEDED"
        ) as stream:
            stream.seek(offset)
            data = stream.read(65536)
            at_end = stream.tell() == os.fstat(stream.fileno()).st_size
    except FileNotFoundError:
        pass  # The worker may still be starting or admission may have failed.
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    text = decoder.decode(data, final=at_end and attempt["state"] != "RUNNING")
    pending, _ = decoder.getstate()
    return {
        "text": text,
        "offset": offset,
        "next_offset": offset + len(data) - len(pending),
        "attempt": number,
    }


def _details(root: Path, run: dict) -> dict:
    """Bounded diagnostic views. Import verification certifies complete evidence."""
    data = {
        "attempt": None,
        "stdout_tail": "",
        "stderr_tail": "",
        "checkpoints": [],
        "checkpoint_count": 0,
        "gpu_models": [],
        "workspace_retention": "Unregistered workspace files are retained only on the host.",
    }
    if not run["attempts"]:
        return data
    attempt = run["attempts"][-1]
    data["attempt"] = attempt["number"]
    data["gpu_models"] = [
        device["name"] for device in attempt["resources"].get("inventory", [])
    ]
    folder = execution._attempt_dir(root, run["id"], attempt["number"])
    for channel in ("stdout", "stderr"):
        try:
            with tracking.open_log(folder, f"{channel}.log") as stream:
                stream.seek(max(0, os.fstat(stream.fileno()).st_size - 4096))
                data[f"{channel}_tail"] = stream.read(4096).decode(
                    "utf-8", errors="replace"
                )
        except FileNotFoundError:
            pass
    records = tracking.inventory(
        folder, verified=attempt["state"] == "SUCCEEDED", require_owner=True
    )
    for record in records:
        if record["kind"] == "checkpoint":
            data["checkpoint_count"] += 1
            if len(data["checkpoints"]) < 64:
                data["checkpoints"].append(
                    {
                        "attempt": attempt["number"],
                        "name": record["name"],
                        "size": record["size"],
                    }
                )
    return data


def dispatch(request: dict, stdin: BinaryIO, stdout: BinaryIO) -> dict | None:
    if (
        request.get("protocol") != snapshots.PROTOCOL
        or request.get("labkit_version") != snapshots.PACKAGE_VERSION
    ):
        raise ValueError("incompatible remote LabKit protocol or package version")
    root = Path(request["root"])
    op = request["op"]
    p = request["payload"]
    queue_id = _queue_id(root, op == "doctor")
    if op != "doctor" and p.get("queue_id") != queue_id:
        raise ValueError("remote queue identity changed; action refused")
    if op == "doctor":
        gpu_error = None
        try:
            gpus = resources.discover()
        except resources.ResourceUnavailable as exc:
            gpus, gpu_error = [], str(exc)
        reply = {
            "protocol": snapshots.PROTOCOL,
            "labkit_version": snapshots.PACKAGE_VERSION,
            "hostname": socket.gethostname(),
            "python": sys.executable,
            "python_version": platform.python_version(),
            "gpus": gpus,
            "gpu_error": gpu_error,
        }
    elif op == "validate_resources":
        from .config import resource_request

        request = resource_request(p["request"])
        if p["request"] != request:
            raise ValueError(
                "remote resource validation requires a fully resolved request"
            )
        devices, discovery_error = [], None
        if request["gpus"]:
            try:
                devices = resources.discover()
            except resources.ResourceUnavailable as exc:
                discovery_error = str(exc)
        with execution._connection(root) as db:
            active = [
                json.loads(row[0])
                for row in db.execute(
                    "SELECT resources FROM attempts WHERE state='RUNNING'"
                )
            ]
        reply = {
            "preview": resources.allocation(request, devices, active, discovery_error),
            "reservation": False,
        }
    elif op == "need":
        files = p["files"]
        reply = {
            "missing": sorted(
                {
                    f["sha256"]
                    for f in files
                    if not snapshots.has_blob(root, f["sha256"], f["size"])
                }
            )
        }
    elif op == "put":
        snapshots.store_blob(root, p["sha256"], p["size"], stdin)
        reply = {"sha256": p["sha256"]}
    elif op == "submit":
        _check_deadline(p.get("admit_before"))
        snapshot = _identifier(p["snapshot"], "snapshot", 64)
        manifest = p["manifest"]
        batch_id = _identifier(p["batch_id"], "batch_id")
        ids = [_identifier(i, "run_id") for i in p["run_ids"]]
        jobs = p["jobs"]
        if type(jobs) is not int or not 1 <= jobs <= 65535:
            raise ValueError("jobs must be an integer in 1..65535")
        if not ids or len(ids) != len(set(ids)) or len(ids) != len(manifest["configs"]):
            raise ValueError("one distinct run ID is required per resolved config")
        source = snapshots.materialize(root, manifest, snapshot)
        execution.submit(
            root,
            manifest["configs"],
            _remote={
                "batch_id": batch_id,
                "run_ids": ids,
                "snapshot": snapshot,
                "manifest": manifest,
                "source": source,
                "jobs": jobs,
                "admit_before": p.get("admit_before"),
            },
        )
        _start_drainer(root, batch_id)
        reply = {"batch_id": batch_id, "run_ids": ids, "snapshot": snapshot}
    elif op in {"status", "cancel", "recover", "logs", "manifest", "get"}:
        run_id = _identifier(p["run_id"], "run_id")
        snapshot = _identifier(p["snapshot"], "snapshot", 64)
        reply = _status(root, run_id, snapshot)
        run = reply["run"]
        if op == "status" and p.get("details", True):
            try:
                details = _details(root, run)
            except (ValueError, OSError, RecursionError) as exc:
                details = {
                    "error": f"Cannot read attempt diagnostics ({type(exc).__name__})"
                }
            if reply["diagnostics_error"]:
                details["progress_error"] = reply["diagnostics_error"]
            reply["details"] = details
        elif op == "cancel":
            if run["state"] in ("QUEUED", "RUNNING"):
                execution.cancel(root, run_id)
            reply = _status(root, run_id, snapshot)
        elif op == "recover":
            _check_deadline(p.get("admit_before"))
            with execution._connection(root) as db:
                stored = execution._ssh_batch(db, run["batch_id"])["admit_before"]
            if p.get("admit_before") != stored:
                raise ValueError(
                    "recovery admission deadline differs from the original authorization"
                )
            execution.recover(root)
            if run["state"] in ("QUEUED", "RUNNING"):
                _start_drainer(root, run["batch_id"])
            reply = _status(root, run_id, snapshot)
        elif op == "logs":
            reply = _logs(root, run, p)
        elif op in ("manifest", "get"):
            from . import remote_evidence

            number = p["attempt"]
            if type(number) is not int or number < 1:
                raise ValueError("attempt must be a positive integer")
            if op == "get":
                with remote_evidence.open_evidence_file(
                    root, run_id, number, snapshot, p["path"]
                ) as stream:
                    shutil.copyfileobj(stream, stdout, 1024 * 1024)
                stdout.write(_TRAILER + queue_id.encode("ascii"))
                return None
            reply = remote_evidence.describe(root, run_id, number, snapshot)
    else:
        raise ValueError("unsupported SSH host operation")
    return {**reply, "queue_id": queue_id}


def main() -> int:
    try:
        if importlib.metadata.version("labkit-workbench") != snapshots.PACKAGE_VERSION:
            raise ValueError(
                "installed LabKit distribution version differs from the remote host protocol package"
            )
        if len(sys.argv) == 4 and sys.argv[1] == "drain":
            _drain(Path(sys.argv[2]), sys.argv[3])
            return 0
        if len(sys.argv) == 3 and sys.argv[1] == "upload":
            request = tracking._json(
                base64.b64decode(sys.argv[2], altchars=b"-_", validate=True)
            )
            if request["op"] != "put":
                raise ValueError("upload requires put operation")
        elif len(sys.argv) == 1:
            raw = sys.stdin.buffer.read(_MAX_CONTROL + 1)
            if len(raw) > _MAX_CONTROL:
                raise ValueError("request exceeds control-message limit")
            request = tracking._json(raw)
            if request["op"] == "put":
                raise ValueError("put requires upload mode")
        else:
            raise ValueError("invalid SSH host command")
        result = dispatch(request, sys.stdin.buffer, sys.stdout.buffer)
        if result is not None:
            sys.stdout.write(json.dumps(result, allow_nan=False, separators=(",", ":")))
        return 0
    except (
        ValueError,
        KeyError,
        TypeError,
        OSError,
        RuntimeError,
        sqlite3.Error,
    ) as exc:
        # Only a single controlled diagnostic from the helper reaches the client.
        print("LABKIT_ERROR " + str(exc).replace("\n", " ")[:1000], file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
