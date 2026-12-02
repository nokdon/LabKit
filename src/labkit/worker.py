"""One detached attempt supervisor. Invoked by the local scheduler."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Protocol

from . import execution as queue
from . import tracking

# The child cannot start researcher code until its process session identity has
# committed to disk. Loss of the supervisor closes this pipe and aborts launch.
_GATE = """
import os, sys
fd = int(sys.argv[1])
released = os.read(fd, 1)
os.close(fd)
if released != b'x':
    sys.exit(125)
os.execv(sys.executable, [sys.executable, '-u', sys.argv[2]])
"""


class ExecutionBackend(Protocol):
    """Own script launch, monitoring and cleanup for one admitted attempt."""

    def execute(
        self,
        project: Path,
        run: dict,
        attempt: dict,
        config: dict,
        env: dict,
        folder: Path,
    ) -> tuple[str, str | None, int]: ...


class LocalExecutor:
    def execute(
        self,
        project: Path,
        run: dict,
        attempt: dict,
        config: dict,
        env: dict,
        folder: Path,
    ) -> tuple[str, str | None, int]:
        source = run.get("_source_project", project)
        work = (source / config["working_dir"]).resolve()
        script = (work / config["entrypoint"]).resolve()
        if (
            not work.is_relative_to(source)
            or not script.is_relative_to(source)
            or not script.is_file()
        ):
            raise ValueError(
                f"Entrypoint must be an existing file in the project: {script}"
            )

        read_end, write_end = os.pipe()
        process = None
        identity = ""
        try:
            with (
                (folder / "stdout.log").open("xb") as stdout,
                (folder / "stderr.log").open("xb") as stderr,
            ):
                process = subprocess.Popen(
                    [
                        sys.executable,
                        "-I",
                        "-S",
                        "-c",
                        _GATE,
                        str(read_end),
                        str(script),
                    ],
                    cwd=work,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=stdout,
                    stderr=stderr,
                    pass_fds=(read_end,),
                    start_new_session=True,
                )
            identity = queue._identity(process.pid)
            if not identity:
                raise RuntimeError("Experiment launch gate exited before registration")
            with queue._connection(project, write=True) as db:
                cancelled = queue._row(db, run["id"])["cancel_requested"]
                db.execute(
                    "UPDATE attempts SET child_pid=?,child_identity=? WHERE run_id=? AND number=?",
                    (process.pid, identity, run["id"], attempt["number"]),
                )
            start = time.monotonic()
            deadline = None if config["timeout"] is None else start + config["timeout"]
            reason = None
            if (
                run.get("_admit_before") is not None
                and time.time() >= run["_admit_before"]
            ):
                reason = "Remote admission authorization expired before script launch"
            elif not cancelled:
                os.write(write_end, b"x")
            else:
                reason = "Cancellation requested before script launch"
            os.close(write_end)
            write_end = -1
            while reason is None:
                # Leave the leader's PID reserved until the group has been cleaned.
                status = os.waitid(
                    os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT
                )
                if status is not None:
                    if queue._session_members(process.pid):
                        reason = "Entrypoint returned with live subprocesses; wait for child work before exit"
                    break
                with queue._connection(project) as db:
                    if db.execute(
                        "SELECT cancel_requested FROM runs WHERE id=?", (run["id"],)
                    ).fetchone()[0]:
                        reason = "Cancellation requested"
                remaining = 0.06 if deadline is None else deadline - time.monotonic()
                if remaining <= 0:
                    reason = (
                        f"Execution exceeded timeout of {config['timeout']} seconds"
                    )
                if reason is None:
                    time.sleep(min(0.06, remaining))
            queue._stop_session(process.pid, identity)
            code = process.wait()
            if reason is not None or code:
                return (
                    "FAILED",
                    reason or f"Experiment exited with code {code}; inspect stderr.log",
                    code,
                )
            return "SUCCEEDED", None, code
        finally:
            os.close(read_end)
            if write_end >= 0:
                os.close(write_end)
            if process is not None and process.returncode is None and identity:
                queue._stop_session(process.pid, identity)
                process.wait()


def supervise(
    project: Path, run_id: str, number: int, backend: ExecutionBackend | None = None
) -> None:
    start = time.monotonic()
    with queue._connection(project, write=True) as db:
        attempt = db.execute(
            "SELECT * FROM attempts WHERE run_id=? AND number=?", (run_id, number)
        ).fetchone()
        if (
            attempt is None
            or attempt["state"] != "RUNNING"
            or attempt["worker_pid"] != os.getpid()
        ):
            return  # Scheduler died before committing the claim or assignment changed.
        run = dict(queue._row(db, run_id))
        remote = queue._ssh_batch(db, run["batch_id"])
    state, reason, code = "FAILED", None, None
    try:
        config = queue._config(run, project)
        assigned = json.loads(attempt["resources"])
        folder = queue._attempt_dir(project, run_id, number)
        folder.mkdir(parents=True, exist_ok=False)
        config_file = folder.parents[1] / "config.json"
        evidence = folder / "environment.json"
        source = project
        if remote is not None:
            from . import snapshots

            manifest = json.loads(remote["manifest"])
            frozen = snapshots.materialize(project, manifest, remote["snapshot"])
            # A common script writes relative scratch files and then removes
            # them. Give every attempt its own directory and independent inodes
            # even on hosts where the researcher logs in as root.
            source = folder / "workspace"
            source.mkdir(mode=0o700)
            for entry in manifest["files"]:
                target = source / entry["path"]
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(tracking.owned_path(frozen, entry["path"]), target)
            snapshots.verify_selected(source, manifest)
            run["_source_project"] = source
            run["_admit_before"] = remote["admit_before"]
        captured = tracking.capture_environment(source, config, assigned)
        if remote is not None:
            captured["remote_snapshot"] = remote["snapshot"]
            if os.environ.get("MODAL_SANDBOX_ID") and os.environ.get("MODAL_IMAGE_ID"):
                captured["modal_runtime"] = {
                    "sandbox_id": os.environ["MODAL_SANDBOX_ID"],
                    "image_id": os.environ["MODAL_IMAGE_ID"],
                }
        tracking.write_json(evidence, captured)
        with tracking._plain_reader(evidence) as stream:
            original_environment = hashlib.file_digest(stream, "sha256").digest()
        if "admission_error" in assigned:
            raise RuntimeError(assigned["admission_error"])
        env = queue._python_environment()
        # Clear any parent LabKit session before exporting this attempt's identity.
        env = {k: v for k, v in env.items() if not k.startswith("LABKIT_")}
        env.update(config["env"])
        if config["source_files"] or remote is not None:
            # Timestamp-based bytecode caches can match a same-size edit in the
            # same second. Keep opted-in source evidence consistent with imports,
            # including imports in the researcher's own Python subprocesses.
            if "PYTHONPYCACHEPREFIX" in config["env"]:
                raise ValueError(
                    "source_files uses an attempt-local Python cache; remove env.PYTHONPYCACHEPREFIX"
                )
            env["PYTHONPYCACHEPREFIX"] = str(folder / ".bytecode")
            env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
        env.update(assigned["environment"])
        env.update(
            LABKIT_CONFIG=str(config_file),
            LABKIT_ATTEMPT_DIR=str(folder),
            LABKIT_RUN_ID=run_id,
            LABKIT_RESOURCES=json.dumps(assigned),
        )
        if attempt["resume"]:
            previous, name = json.loads(attempt["resume"])
            env["LABKIT_RESUME"] = str(
                queue._checkpoint(project, run_id, previous, name)
            )
        executor = LocalExecutor() if backend is None else backend
        state, reason, code = executor.execute(
            project, run, attempt, config, env, folder
        )
        if state == "SUCCEEDED":
            queue._config(run, project)
            if remote is not None:
                snapshots.verify_selected(source, manifest)
            with tracking._plain_reader(evidence) as stream:
                if (
                    hashlib.file_digest(stream, "sha256").digest()
                    != original_environment
                ):
                    raise ValueError(
                        "Launch environment.json changed during experiment execution"
                    )
            tracking.finalize_outputs(folder, config)
    except Exception as exc:
        state, reason = "FAILED", f"{type(exc).__name__}: {exc}"
    with queue._connection(project, write=True) as db:
        stored = db.execute(
            "SELECT child_pid,child_identity FROM attempts WHERE run_id=? AND number=?",
            (run_id, number),
        ).fetchone()
        if stored["child_pid"] and queue._session_members(stored["child_pid"]):
            # A failed cleanup must leave ownership attached for explicit recovery.
            raise RuntimeError("Child session is still alive; keeping its reservation")
        queue._finish(db, run_id, number, state, reason, code, time.monotonic() - start)


if __name__ == "__main__":
    supervise(Path(sys.argv[1]), sys.argv[2], int(sys.argv[3]))
