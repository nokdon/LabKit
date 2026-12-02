"""Client concurrency over real host workers and a deliberately stalled file read."""

from concurrent.futures import ThreadPoolExecutor
import io
import json
from threading import Event
import time

from labkit import execution, remote, remote_host, snapshots

from .test_ssh_host import direct, exercise


def test_cancellation_of_running_sibling_proceeds_during_blocked_download(
    tmp_path, monkeypatch
):
    host, client = tmp_path / "host", tmp_path / "client"
    request = exercise(
        client,
        seeds=(5, 13),
        script="""import os,time
from pathlib import Path
from labkit import Experiment
with Experiment.from_environment() as e:
    if e.seed==13:
        (Path(os.environ['LABKIT_ATTEMPT_DIR'])/'ready').touch()
        time.sleep(20)
    val=sum(i*i for i in range(e.seed))
    e.save_artifact('moment.txt', str(val))
    e.log(metrics={'moment': val}, step=0)
""",
    )
    (client / "labkit.profiles.json").write_text(
        json.dumps(
            {
                "local_fixture": {
                    "backend": "ssh",
                    "host": "offline.invalid",
                    "root": str(host),
                    "python": "/venv/bin/python",
                }
            }
        )
    )
    transfer_started = Event()
    release_transfer = Event()
    monkeypatch.setattr(remote_host, "_start_drainer", lambda *args: None)
    monkeypatch.setattr(remote_host.resources, "discover", lambda: [])

    class Host:
        def call(self, operation, payload, *, source=None, destination=None):
            if operation == "get":
                transfer_started.set()
                if not release_transfer.wait(15):
                    raise TimeoutError("test file transfer never released")
                with destination.open("wb") as stream:
                    remote_host.dispatch(
                        {
                            "root": str(host),
                            "protocol": snapshots.PROTOCOL,
                            "labkit_version": snapshots.PACKAGE_VERSION,
                            "op": "get",
                            "payload": payload,
                        },
                        io.BytesIO(),
                        stream,
                    )
                    # The SSH transport normally validates and removes the binary framing.
                    position = stream.tell()
                with destination.open("r+b") as stream:
                    trailer = remote_host._TRAILER + payload["queue_id"].encode("ascii")
                    stream.seek(position - len(trailer))
                    assert stream.read() == trailer
                    stream.truncate(position - len(trailer))
                return {"queue_id": payload["queue_id"]}
            return direct(
                host, operation, payload, source.read_bytes() if source else b""
            )

    monkeypatch.setattr(remote, "_connection", lambda *args, **kwargs: Host())
    plan = remote.prepare(
        client,
        request["manifest"]["configs"],
        backend="ssh",
        name="local_fixture",
        jobs=2,
    )
    batch = plan["batch_id"]
    quick, slow = plan["run_ids"]
    remote.send(client, batch)
    with ThreadPoolExecutor(3) as pool:
        running = pool.submit(execution.drain, host, batch_id=batch, jobs=2)
        try:
            until = time.monotonic() + 15
            while (
                execution.inspect_run(host, quick)["state"] != "SUCCEEDED"
                or not (execution._attempt_dir(host, slow, 1) / "ready").exists()
            ):
                assert time.monotonic() < until
                time.sleep(0.025)
            download = pool.submit(remote.sync, client, quick)
            assert transfer_started.wait(4)
            cancelled = pool.submit(remote.cancel, client, slow)
            # If controller lock scope includes every sibling in a batch, this times out.
            result = cancelled.result(timeout=3)
            assert result["cancel_requested"]
            assert not download.done()
            running.result(timeout=4)
            assert execution.inspect_run(host, slow)["state"] == "CANCELLED"
            release_transfer.set()
            assert download.result(timeout=5)["state"] == "SUCCEEDED"
            assert (
                execution._attempt_dir(client, quick, 1) / "artifacts/moment.txt"
            ).read_text() == "30"
        finally:
            release_transfer.set()
            if execution.inspect_run(host, slow)["state"] in ("QUEUED", "RUNNING"):
                execution.cancel(host, slow)


def test_same_run_observations_keep_one_lock_across_submission_ack(
    tmp_path, monkeypatch
):
    from contextlib import contextmanager

    client = tmp_path / "client"
    request = exercise(client, seeds=(23,))
    (client / "labkit.profiles.json").write_text(
        json.dumps(
            {
                "test": {
                    "backend": "ssh",
                    "host": "offline.invalid",
                    "root": "/host",
                    "python": "/venv/bin/python",
                }
            }
        )
    )
    plan = remote.prepare(
        client, request["manifest"]["configs"], backend="ssh", name="test", jobs=1
    )
    batch, rid = plan["batch_id"], plan["run_ids"][0]
    remote._update(client, "UPDATE batches SET phase='SUBMITTING' WHERE id=?", (batch,))
    monkeypatch.setattr(remote, "_connection", lambda *a, **k: None)
    monkeypatch.setattr(remote, "_session", lambda *a: None)
    requested, early_entered, late_requested, late_entered, release = [
        Event() for _ in range(5)
    ]
    real = remote._lock

    @contextmanager
    def instrument(project, key, *, purpose="remote"):
        if key == batch and not early_entered.is_set():
            requested.set()
        if early_entered.is_set():
            late_requested.set()
        with real(project, key, purpose=purpose):
            yield

    def observe(entered, hold):
        with remote._using(client, batch, run_id=rid):
            entered.set()
            if hold:
                assert release.wait(5)

    with ThreadPoolExecutor(2) as pool:
        try:
            # Sender owns the batch lock until the provider acknowledges the run.
            with real(client, batch):
                monkeypatch.setattr(remote, "_lock", instrument)
                early = pool.submit(observe, early_entered, True)
                assert requested.wait(2)
                remote._update(
                    client, "UPDATE batches SET phase='ACCEPTED' WHERE id=?", (batch,)
                )
            assert early_entered.wait(2)
            late = pool.submit(observe, late_entered, False)
            assert late_requested.wait(2)
            assert not late_entered.wait(0.2), (
                "same run observed concurrently across admission"
            )
            release.set()
            early.result(timeout=2)
            late.result(timeout=2)
        finally:
            release.set()
