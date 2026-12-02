"""Cross-component regression for idempotent imports into damaged local storage."""

import os
import shutil
import uuid

import pytest

from labkit import config, execution, remote_evidence, snapshots
from .test_researcher_cli import cli, lab, settled


def test_repeated_full_import_refuses_a_fifo_substituted_for_registered_data(tmp_path):
    project, host, laptop = (tmp_path / name for name in ("source", "host", "laptop"))
    for directory in (project, host, laptop):
        directory.mkdir()
    entry = project / "moment.py"
    entry.write_text(
        "from labkit import Experiment\nwith Experiment.from_environment() as e:\n"
        "    e.save_artifact('moment.txt', str(sum(range(e.seed))))\n"
    )
    runs = list(
        config.plan(
            {
                "name": "moment",
                "entrypoint": "moment.py",
                "seeds": [6],
                "artifacts": ["moment.txt"],
            },
            project,
        ).runs()
    )
    manifest = snapshots.build(project, runs)
    digest = snapshots.digest(manifest)
    record = manifest["files"][0]
    with entry.open("rb") as stream:
        snapshots.store_blob(host, record["sha256"], record["size"], stream)
    batch, rid = uuid.uuid4().hex, uuid.uuid4().hex
    source = snapshots.materialize(host, manifest, digest)
    execution.submit(
        host,
        runs,
        _remote={
            "batch_id": batch,
            "run_ids": [rid],
            "snapshot": digest,
            "manifest": manifest,
            "source": source,
            "jobs": 1,
        },
    )
    execution.drain(host, batch_id=batch)
    run = execution.inspect_run(host, rid)
    assert run["state"] == "SUCCEEDED"
    run["attempts"][0]["admission"] = execution.attempt_binding(host, rid, 1)
    descriptor = remote_evidence.describe(host, rid, 1, digest)

    def import_run():
        return remote_evidence.sync(
            laptop,
            run_id=rid,
            batch_id=batch,
            config=runs[0],
            snapshot=digest,
            run=run,
            descriptors=[descriptor],
            fetch=lambda n, p, out: shutil.copyfile(
                execution._attempt_dir(host, rid, n) / p, out
            ),
        )

    assert import_run()["state"] == "SUCCEEDED"
    output = execution._attempt_dir(laptop, rid, 1) / "artifacts/moment.txt"
    assert output.read_text() == "15"
    output.unlink()
    os.mkfifo(output)
    with pytest.raises(ValueError, match="regular file"):
        import_run()
    with pytest.raises(ValueError, match="regular file"):
        remote_evidence.verify_import(laptop, rid)


def test_missing_import_marker_cannot_requeue_remote_failure_with_sdk(lab):
    project, _ = lab
    (project / "fail.py").write_text(
        "raise ArithmeticError('seed retained for review')\n"
    )
    (project / "fail.yaml").write_text(
        "name: expected_failure\nentrypoint: fail.py\nseeds: [19]\n"
        "execution: {backend: ssh, profile: lab}\n"
    )
    rid = cli(project, "run", "fail.yaml")["run_ids"][0]
    assert settled(project, rid)["remote_state"] == "FAILED"
    cli(project, "remote", "sync", rid)
    with execution._connection(project, write=True) as db:
        db.execute("DELETE FROM remote_imports WHERE run_id=?", (rid,))
    assert cli(project, "verify", rid, ok=False).returncode
    with pytest.raises(ValueError, match="remote|Remote"):
        execution.retry(project, rid)
    assert execution.inspect_run(project, rid)["state"] == "FAILED"
