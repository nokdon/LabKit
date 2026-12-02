"""Entrypoint in a Modal Sandbox with a pre-mounted dedicated Volume v2."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
import hashlib
import importlib.metadata
import io
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from typing import BinaryIO

from . import execution, remote_evidence, snapshots, tracking
from .remote_host import _identifier


def _publish(
    path: Path, src: BinaryIO, checksum: str, size: int, *, reuse: bool
) -> None:
    """Atomically publish immutable bytes in this batch's single-writer prefix."""
    parent = snapshots.safe_root(path.parent)
    parent.mkdir(parents=True, exist_ok=True)
    if reuse and path.exists():
        snapshots.check_bytes(path, checksum, size)
        return
    with tempfile.NamedTemporaryFile(dir=parent, delete=False) as out:
        staged = Path(out.name)
        try:
            observed = hashlib.sha256()
            count = 0
            while block := src.read(1024 * 1024):
                count += len(block)
                if count > size:
                    raise ValueError("published evidence exceeds its admitted size")
                observed.update(block)
                out.write(block)
            if count != size or checksum != observed.hexdigest():
                raise ValueError("published evidence failed its size or SHA-256 check")
            out.flush()
            os.fsync(out.fileno())
            try:
                os.link(staged, path)
            except FileExistsError:
                if not reuse:
                    raise ValueError(
                        "prior Sandbox writer or descriptor already present"
                    ) from None
                snapshots.check_bytes(path, checksum, size)
            tracking._fsync_dir(parent)
        finally:
            staged.unlink(missing_ok=True)


def _marker(path: Path, document: dict) -> None:
    data = snapshots.canonical(document)
    _publish(
        path, io.BytesIO(data), hashlib.sha256(data).hexdigest(), len(data), reuse=False
    )


def _export(
    prefix: Path,
    project: Path,
    run: dict,
    plan: dict,
    plan_sha256: str,
    runtime: dict,
    commit,
) -> None:
    descriptors = []
    for row in run["attempts"]:
        n = row["number"]
        descriptor = remote_evidence.describe(project, run["id"], n, plan["snapshot"])
        folder = execution._attempt_dir(project, run["id"], n)
        evidence = tracking.read_environment(
            folder, verified=row["state"] == "SUCCEEDED"
        )
        if evidence is not None and evidence.get("modal_runtime") != runtime:
            raise ValueError("attempt evidence belongs to a different Modal runtime")
        row["admission"] = descriptor["admission"]
        descriptors.append(descriptor)
        for record in descriptor["files"]:
            with remote_evidence.open_evidence_file(
                project, run["id"], n, plan["snapshot"], record["path"]
            ) as src:
                _publish(
                    prefix / "results" / record["sha256"],
                    src,
                    record["sha256"],
                    record["size"],
                    reuse=True,
                )
    commit()
    _marker(
        prefix / "runs" / run["id"] / "descriptor.json",
        {
            "queue_id": plan["queue_id"],
            "snapshot": plan["snapshot"],
            "plan_sha256": plan_sha256,
            **runtime,
            "run": run,
            "descriptors": descriptors,
        },
    )
    commit()


def run(
    volume: Path,
    batch: str,
    *,
    scratch: Path,
    plan_sha256: str,
    commit: Callable[[], None],
) -> int:
    """Run one pre-authorized batch, committing each terminal run's complete evidence."""
    _identifier(batch, "batch_id")
    snapshots.validate_digest(plan_sha256)
    volume = snapshots.safe_root(volume)
    scratch = snapshots.safe_root(scratch)
    if scratch.is_relative_to(volume) or volume.is_relative_to(scratch):
        raise ValueError("local execution scratch must be separate from the Volume")
    scratch.mkdir(mode=0o700, parents=True, exist_ok=True)
    if any(scratch.iterdir()):
        raise ValueError("a fresh empty local execution directory is required")
    prefix = snapshots.safe_root(volume / "labkit" / batch)
    plan = tracking._read_json(prefix / "plan.json", None)
    if (
        not isinstance(plan, dict)
        or snapshots.digest(plan) != plan_sha256
        or plan.get("batch_id") != batch
    ):
        raise ValueError(
            "mounted execution plan differs from authorized plan digest or batch"
        )
    _identifier(plan["queue_id"], "queue_id")
    sandbox_id = os.environ.get("MODAL_SANDBOX_ID", "")
    image_id = os.environ.get("MODAL_IMAGE_ID", "")
    if not re.fullmatch(r"sb-[A-Za-z0-9]+", sandbox_id):
        raise ValueError("provider runtime Sandbox identity is missing or invalid")
    if not re.fullmatch(r"im-[A-Za-z0-9]+", image_id) or image_id != plan["image_id"]:
        raise ValueError("provider runtime image differs from the authorized plan")
    runtime = {"sandbox_id": sandbox_id, "image_id": image_id}
    ids = [_identifier(r, "run_id") for r in plan["run_ids"]]
    jobs = plan["jobs"]
    if type(jobs) is not int or jobs < 1 or jobs > 65535:
        raise ValueError("invalid Sandbox jobs limit")
    manifest = plan["manifest"]
    snapshots.validate_manifest(manifest)
    if snapshots.digest(manifest) != plan["snapshot"]:
        raise ValueError(
            "mounted source manifest differs from authorized snapshot digest"
        )
    if len(set(ids)) != len(ids) or len(ids) != len(manifest["configs"]):
        raise ValueError("run IDs must match resolved configurations one-to-one")

    for record in manifest["files"]:
        sha = record["sha256"]
        path = tracking.owned_path(prefix, f"inputs/{sha}")
        with tracking._plain_reader(path) as src:
            snapshots.store_blob(scratch, sha, record["size"], src)
    source = snapshots.materialize(scratch, manifest, plan["snapshot"])
    if (prefix / "runs").exists() or (prefix / "results").exists():
        raise ValueError("existing durable Sandbox evidence; refusing to re-execute")
    # Even a preemption before the first result must not execute a second time.
    _marker(
        prefix / "runner-started.json",
        {"batch_id": batch, "plan_sha256": plan_sha256, **runtime},
    )
    commit()
    execution.submit(
        scratch,
        manifest["configs"],
        _remote={
            "batch_id": batch,
            "run_ids": ids,
            "snapshot": plan["snapshot"],
            "manifest": manifest,
            "jobs": jobs,
            "source": source,
        },
    )
    pending = set(ids)
    failed = False
    with ThreadPoolExecutor(max_workers=1) as pool:
        drainer = pool.submit(execution.drain, scratch, batch_id=batch, jobs=jobs)
        try:
            while pending:
                if drainer.done():
                    drainer.result()
                for summary in execution.list_runs(scratch, batch):
                    rid = summary["id"]
                    if rid in pending and summary["state"] in remote_evidence.TERMINAL:
                        run_info = execution.inspect_run(scratch, rid)
                        _export(
                            prefix,
                            scratch,
                            run_info,
                            plan,
                            plan_sha256,
                            runtime,
                            commit,
                        )
                        failed |= run_info["state"] != "SUCCEEDED"
                        pending.remove(rid)
                if pending:
                    time.sleep(0.1)
            drainer.result()
        except BaseException:
            for summary in execution.list_runs(scratch, batch):
                if summary["state"] in ("QUEUED", "RUNNING"):
                    try:
                        execution.cancel(scratch, summary["id"])
                    except ValueError:
                        pass  # The worker may have finished during cancellation.
            raise
    return int(failed)


def main():
    if len(sys.argv) != 3:
        raise ValueError("expected BATCH_ID and SHA-256 of the authorized plan")
    if importlib.metadata.version("labkit-workbench") != snapshots.PACKAGE_VERSION:
        raise ValueError("Sandbox LabKit installation version mismatch")
    with tempfile.TemporaryDirectory(prefix="labkit-sandbox-") as path:
        return run(
            Path("/labkit-volume"),
            sys.argv[1],
            scratch=Path(path),
            plan_sha256=sys.argv[2],
            commit=lambda: subprocess.run(["sync", "/labkit-volume"], check=True),
        )


if __name__ == "__main__":
    sys.exit(main())
