"""Independent controller acceptance tests. The only transport is an offline stub."""

import json
from pathlib import Path

import pytest

from labkit import config, remote, snapshots, vast

from .test_financial_acceptance import (
    ProviderFixture,
    prepare as prepare_lease,
    authorize,
)


def study(project: Path, backend="ssh", instance=None):
    profile = {
        "backend": backend,
        "host": "example.invalid",
        "root": "/research",
        "python": "/python",
    }
    if instance is not None:
        profile.update(instance_id=instance, authorize_existing_instance=instance)
    (project / "labkit.profiles.json").write_text(json.dumps({"test": profile}))
    (project / "sum.py").write_text("print(sum(range(10)))\n")
    cfgs = config.plan(
        {"name": "sum", "entrypoint": "sum.py", "seeds": [9]}, project
    ).runs()
    return remote.prepare(project, cfgs, backend=backend, name="test", jobs=1)


class Transport:
    def __init__(self):
        self.operations = []

    def call(self, operation, payload, **kwargs):
        self.operations.append(operation)
        qid = "20" * 16
        if operation == "doctor":
            return {
                "protocol": snapshots.PROTOCOL,
                "labkit_version": snapshots.PACKAGE_VERSION,
                "queue_id": qid,
            }
        if operation == "need":
            return {"missing": [], "queue_id": qid}
        if operation == "submit":
            return {
                k: payload[k] for k in ("batch_id", "run_ids", "snapshot", "queue_id")
            }
        raise AssertionError(operation)


def test_staged_work_cannot_dispatch_after_managed_lease_deadline(
    tmp_path, monkeypatch
):
    api = ProviderFixture()
    lease = authorize(tmp_path, api, prepare_lease(tmp_path, api))
    batch = study(tmp_path, "vast", lease["instance_id"])
    monkeypatch.setattr(vast.time, "time", lambda: lease["deadline"] + 0.1)
    transport = Transport()
    monkeypatch.setattr(remote, "_connection", lambda *args, **kwargs: transport)
    with pytest.raises(ValueError, match="deadline|lease"):
        remote.send(tmp_path, batch["batch_id"])
    assert "submit" not in transport.operations


def test_aborted_staged_work_retains_terminal_state_when_host_is_offline(
    tmp_path, monkeypatch
):
    batch = study(tmp_path)

    def offline(*args, **kwargs):
        raise ConnectionError("offline host")

    monkeypatch.setattr(remote, "_connection", offline)
    try:
        remote.status(tmp_path, batch["run_ids"][0])
    except (ValueError, OSError):
        pass
    remote.abort_staged(tmp_path, batch["batch_id"])
    assert remote.list_jobs(tmp_path)[0]["state"] == "CANCELLED"


def test_uncertain_submission_with_cancel_intent_does_not_create_new_work(
    tmp_path, monkeypatch
):
    batch = study(tmp_path)

    class LostBeforeAdmission(Transport):
        def __init__(self):
            super().__init__()
            self.delivered = []
            self.offline = True

        def call(self, operation, payload, **kwargs):
            if operation == "submit":
                if self.offline:
                    raise ConnectionError("SSH dropped before host admission")
                self.delivered.append(payload["run_ids"])
            if operation == "status":
                raise ValueError("host has no such run")
            return super().call(operation, payload, **kwargs)

    transport = LostBeforeAdmission()
    monkeypatch.setattr(remote, "_connection", lambda *args, **kwargs: transport)
    with pytest.raises(ConnectionError):
        remote.send(tmp_path, batch["batch_id"])
    try:
        remote.cancel(tmp_path, batch["run_ids"][0])
    except (ValueError, OSError):
        pass
    assert remote.list_jobs(tmp_path)[0]["cancel_requested"]
    transport.offline = False
    try:
        remote.recover(tmp_path, batch["batch_id"])
    except (ValueError, OSError):
        pass
    assert not transport.delivered, (
        "recovery created new host work after durable cancellation"
    )


@pytest.mark.parametrize(
    "damage", ["missing", "incomplete", "mixed-local", "missing-both"]
)
def test_lost_controller_catalog_cannot_change_sample_size(
    tmp_path, monkeypatch, damage
):
    import shutil
    import sqlite3
    from labkit import execution, remote_evidence, remote_host, results
    from .test_ssh_host import direct, exercise

    project, host = tmp_path / "project", tmp_path / "host"
    request = exercise(project, seeds=(4, 8))  # sum(j*j for j in range(seed)): 14, 140
    (project / "labkit.profiles.json").write_text(
        json.dumps(
            {
                "test": {
                    "backend": "ssh",
                    "host": "offline.invalid",
                    "root": "/research",
                    "python": "/python",
                }
            }
        )
    )
    monkeypatch.setattr(remote_host, "_start_drainer", lambda *args: None)
    monkeypatch.setattr(remote_host.resources, "discover", lambda: [])

    class Direct:
        def call(self, operation, payload, *, source=None, destination=None):
            if operation == "get":
                with (
                    remote_evidence.open_evidence_file(
                        host,
                        payload["run_id"],
                        payload["attempt"],
                        payload["snapshot"],
                        payload["path"],
                    ) as src,
                    destination.open("wb") as dst,
                ):
                    shutil.copyfileobj(src, dst)
                return {"queue_id": payload["queue_id"]}
            return direct(
                host, operation, payload, source.read_bytes() if source else b""
            )

    monkeypatch.setattr(remote, "_connection", lambda *args, **kwargs: Direct())
    plan = remote.prepare(
        project, request["manifest"]["configs"], backend="ssh", name="test", jobs=1
    )
    batch = plan["batch_id"]
    remote.send(project, batch)
    execution.drain(host, batch_id=batch)
    remote.sync(project, plan["run_ids"][0])
    kwargs = dict(metric="moment", step=0, methods=["mean"])
    with pytest.raises(ValueError):
        results.batch_analysis(project, batch, **kwargs)
    catalog = project / ".labkit" / "remote.sqlite3"
    if damage == "mixed-local":
        remote.sync(project, plan["run_ids"][1])
        assert results.batch_analysis(project, batch, **kwargs)["groups"][0][
            "statistics"
        ]["results"] == {"mean": 77}
        # Reconstruct a collision created by an earlier release or a backup merge.
        local_id = execution.submit(project, [request["manifest"]["configs"][0]])
        with sqlite3.connect(project / ".labkit" / "queue.sqlite3") as db:
            db.execute("UPDATE runs SET batch_id=? WHERE batch_id=?", (batch, local_id))
        with pytest.raises(ValueError):
            remote.require_complete_batch(project, batch)
        return
    elif damage in {"missing", "missing-both"}:
        catalog.rename(catalog.with_suffix(".offline"))
        if damage == "missing-both":
            with sqlite3.connect(project / ".labkit" / "queue.sqlite3") as db:
                db.execute(
                    "DELETE FROM remote_imports WHERE run_id=?", (plan["run_ids"][0],)
                )
    else:
        with sqlite3.connect(catalog) as db:
            db.execute("DELETE FROM jobs WHERE id=?", (plan["run_ids"][1],))
    try:
        summary = results.batch_analysis(project, batch, **kwargs)
    except ValueError:
        return
    pytest.fail(
        f"missing original cohort silently changed the reported analysis: {summary}"
    )


def test_lease_expiring_during_source_upload_blocks_admission(tmp_path, monkeypatch):
    api = ProviderFixture()
    lease = authorize(tmp_path, api, prepare_lease(tmp_path, api))
    batch = study(tmp_path, "vast", lease["instance_id"])
    now = [lease["deadline"] - 0.1]
    monkeypatch.setattr(vast.time, "time", lambda: now[0])

    class SlowUpload(Transport):
        def call(self, operation, payload, **kwargs):
            if operation == "need":
                return {
                    "queue_id": payload["queue_id"],
                    "missing": [f["sha256"] for f in payload["files"]],
                }
            if operation == "put":
                self.operations.append(operation)
                now[0] = lease["deadline"] + 0.1
                return {"queue_id": payload["queue_id"], "sha256": payload["sha256"]}
            return super().call(operation, payload, **kwargs)

    transport = SlowUpload()
    monkeypatch.setattr(remote, "_connection", lambda *args, **kwargs: transport)
    with pytest.raises(ValueError, match="lease|deadline"):
        remote.send(tmp_path, batch["batch_id"])
    assert "put" in transport.operations and "submit" not in transport.operations


@pytest.mark.parametrize("value", ["0", "65536"])
def test_invalid_dispatch_width_is_rejected_by_remote_dry_run(tmp_path, capsys, value):
    from labkit.cli import main

    study(tmp_path)
    (tmp_path / "study.yaml").write_text(
        "name: sum\nentrypoint: sum.py\nexecution: {backend: ssh, profile: test}\n"
    )
    code = main(
        ["--project", str(tmp_path), "run", "study.yaml", "--dry-run", "--jobs", value]
    )
    output = capsys.readouterr()
    assert code != 0, (value, output.out)


def test_remote_submission_id_cannot_claim_an_existing_local_experiment(tmp_path):
    from labkit import execution

    (tmp_path / "sum.py").write_text("print(sum(range(10)))\n")
    (tmp_path / "labkit.profiles.json").write_text(
        json.dumps(
            {
                "test": {
                    "backend": "ssh",
                    "host": "example.invalid",
                    "root": "/research",
                    "python": "/python",
                }
            }
        )
    )
    runs = list(
        config.plan(
            {"name": "moment", "entrypoint": "sum.py", "seeds": [4]}, tmp_path
        ).runs()
    )
    local = execution.submit(tmp_path, runs)
    with pytest.raises(ValueError, match="local|belongs|collision"):
        remote.prepare(
            tmp_path, runs, backend="ssh", name="test", jobs=1, submission_id=local
        )
    assert remote.list_jobs(tmp_path, local) == []


def test_executor_scopes_cancellation_to_selected_backend_and_profile(tmp_path):
    from labkit.backends import executor

    batch = study(tmp_path)
    rid = batch["run_ids"][0]
    for name, profile in [("modal", "test"), ("vast", "test"), ("ssh", "other")]:
        with pytest.raises(ValueError, match="different backend or profile"):
            executor(tmp_path, name, profile).cancel(rid)
    assert not remote.list_jobs(tmp_path)[0]["cancel_requested"]
