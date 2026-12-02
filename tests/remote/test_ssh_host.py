import concurrent.futures
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import uuid

import pytest

from labkit import config, execution, remote_host, snapshots
from labkit.ssh import SSHTransport, SSHUnavailable
from .loopback import loopback


def exercise(project, seeds=(4, 8), *, script=None):
    project.mkdir()
    (project / "moment.py").write_text(
        script
        or "from labkit import Experiment\n"
        "with Experiment.from_environment() as e:\n"
        "    total=sum(j*j for j in range(e.seed))\n"
        "    e.log(metrics={'moment':total},step=0)\n"
        "    print(e.seed, total)\n"
        "    e.save_artifact('moment.txt', str(total))\n"
    )
    plan = config.plan(
        {
            "name": "moment",
            "entrypoint": "moment.py",
            "seeds": list(seeds),
            "metrics": ["moment"],
            "artifacts": ["moment.txt"],
            "resources": {"max_parallel": 2},
        },
        project,
    )
    manifest = snapshots.build(project, list(plan.runs()))
    ids = [uuid.uuid4().hex for _ in seeds]
    return {
        "manifest": manifest,
        "snapshot": snapshots.digest(manifest),
        "jobs": 2,
        "batch_id": uuid.uuid4().hex,
        "run_ids": ids,
    }


def direct(root, op, p, source=b""):
    return remote_host.dispatch(
        {
            "protocol": snapshots.PROTOCOL,
            "labkit_version": snapshots.PACKAGE_VERSION,
            "root": str(root),
            "op": op,
            "payload": p,
        },
        io.BytesIO(source),
        io.BytesIO(),
    )


def test_parallel_duplicate_submissions_share_single_batch(tmp_path, monkeypatch):
    root, project = tmp_path / "host", tmp_path / "research"
    cancel = lambda *a, **k: None
    monkeypatch.setattr(remote_host, "_start_drainer", cancel)
    monkeypatch.setattr(remote_host.resources, "discover", lambda: [])
    key = {"queue_id": direct(root, "doctor", {})["queue_id"]}
    req = exercise(project)
    f = req["manifest"]["files"][0]
    direct(
        root,
        "put",
        {**key, "sha256": f["sha256"], "size": f["size"]},
        (project / "moment.py").read_bytes(),
    )
    original = {**key, **req}
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        responses = list(pool.map(lambda i: direct(root, "submit", original), range(4)))
    assert all(r["run_ids"] == req["run_ids"] for r in responses)
    assert len(execution.list_runs(root)) == 2
    with pytest.raises(ValueError, match="another request"):
        direct(root, "submit", {**original, "run_ids": req["run_ids"][::-1]})
    with pytest.raises(ValueError, match="queue identity"):
        direct(root, "submit", {**original, "queue_id": "0" * 32})
    lookup = {"run_id": req["run_ids"][0], "snapshot": "0" * 64}
    with pytest.raises(ValueError, match="binding"):
        direct(root, "cancel", {**key, **lookup})
    db = root / ".labkit/queue.sqlite3"
    db.rename(db.with_suffix(".held"))
    with pytest.raises(ValueError, match="uninitialized"):
        direct(root, "doctor", {})
    assert not db.exists()


def test_refuse_nonempty_unenrolled_workspace(tmp_path):
    (tmp_path / "keep").write_text("research")
    with pytest.raises(ValueError, match="dedicated"):
        direct(tmp_path, "doctor", {})
    assert [f.name for f in tmp_path.iterdir()] == ["keep"]


def test_refuse_world_writable_queue_root(tmp_path):
    root = tmp_path / "host"
    root.mkdir()
    root.chmod(0o777)
    with pytest.raises(ValueError, match="private permissions"):
        direct(root, "doctor", {})
    assert not list(root.iterdir())
    root.chmod(0o700)
    assert direct(root, "doctor", {})["queue_id"]


def test_parallel_remote_seeds_have_private_relative_scratch(tmp_path, monkeypatch):
    root, project = tmp_path / "host", tmp_path / "research"
    monkeypatch.setattr(remote_host, "_start_drainer", lambda *args: None)
    monkeypatch.setattr(remote_host.resources, "discover", lambda: [])
    script = """from pathlib import Path
import os
import time
from labkit import Experiment
with Experiment.from_environment() as e:
    scratch = Path('scratch.txt')
    scratch.write_text(str(e.seed))
    barrier = Path(os.environ['LABKIT_ATTEMPT_DIR']).parents[3]
    (barrier / f'seed-{e.seed}-ready').touch()
    until = time.monotonic() + 10
    while len(list(barrier.glob('seed-*-ready'))) != 2:
        assert time.monotonic() < until, "independent attempts did not overlap"
        time.sleep(0.01)
    assert int(scratch.read_text()) == e.seed
    value = sum(j*j for j in range(e.seed))
    print('z' * 8192, e.seed)
    e.save_checkpoint('seed.txt', str(e.seed))
    e.log(metrics={'moment': value}, step=0)
    e.save_artifact('moment.txt', str(value))
"""
    req = exercise(project, script=script)
    key = {"queue_id": direct(root, "doctor", {})["queue_id"]}
    record = req["manifest"]["files"][0]
    direct(root, "put", {**key, **record}, script.encode())
    direct(root, "submit", {**key, **req})
    execution.drain(root, batch_id=req["batch_id"], jobs=2)
    for seed, rid in zip((4, 8), req["run_ids"], strict=True):
        run = execution.inspect_run(root, rid)
        assert run["state"] == "SUCCEEDED", run
        folder = execution._attempt_dir(root, rid, 1)
        info = direct(
            root, "status", {**key, "run_id": rid, "snapshot": req["snapshot"]}
        )["details"]
        assert len(info["stdout_tail"].encode()) == 4096
        assert info["stdout_tail"].endswith(f"{seed}\n")
        assert info["checkpoint_count"] == 1
        assert info["checkpoints"] == [{"attempt": 1, "name": "seed.txt", "size": 1}]
        assert (folder / "artifacts/moment.txt").read_text() == str(
            sum(i * i for i in range(seed))
        )
        assert (folder / "workspace/scratch.txt").read_text() == str(seed)
        assert not any(
            "scratch.txt" in item["path"]
            for item in direct(
                root,
                "manifest",
                {**key, "run_id": rid, "snapshot": req["snapshot"], "attempt": 1},
            )["files"]
        )


def _remote_python():
    exe = os.environ.get("LABKIT_SSH_TEST_PYTHON", sys.executable)
    if not shutil.which("sshd") and not Path("/usr/sbin/sshd").exists():
        pytest.skip("local OpenSSH server is unavailable")
    if subprocess.run(
        [
            exe,
            "-I",
            "-c",
            "import importlib.metadata as m; from labkit import snapshots,remote_host; "
            "assert m.version('labkit-workbench') == snapshots.PACKAGE_VERSION",
        ],
        capture_output=True,
    ).returncode:
        pytest.skip(
            "set LABKIT_SSH_TEST_PYTHON to an interpreter containing installed LabKit"
        )
    return exe


def test_real_ssh_host_pin_detach_and_reconnect(tmp_path):
    req = exercise(tmp_path / "study", seeds=(5, 9))
    with loopback(tmp_path / "sshd", _remote_python()) as server:
        t = SSHTransport(server.profile)
        assert t.endpoint() == ("127.0.0.1", server.port)
        key = {"queue_id": t.call("doctor", {})["queue_id"]}
        files = req["manifest"]["files"]
        missing = t.call("need", {**key, "files": files})["missing"]
        for f in files:
            assert f["sha256"] in missing
            t.call(
                "put",
                {**key, "size": f["size"], "sha256": f["sha256"]},
                source=tmp_path / "study" / f["path"],
            )
        assert t.call("need", {**key, "files": files})["missing"] == []
        t.call("submit", {**key, **req})
        server.stop()
        run = {**key, "run_id": req["run_ids"][0], "snapshot": req["snapshot"]}
        with pytest.raises(SSHUnavailable):
            t.call("status", run)
        # Observe completion on the host while the listening SSH service is down.
        deadline = time.monotonic() + 15
        while any(
            r["state"] != "SUCCEEDED"
            for r in execution.list_runs(Path(server.profile["root"]))
        ):
            assert time.monotonic() < deadline, execution.list_runs(
                Path(server.profile["root"])
            )
            time.sleep(0.05)
        server.start()
        success = t.call("status", run)["run"]
        assert success["state"] == "SUCCEEDED" and len(success["attempts"]) == 1
        assert t.call("logs", {**run, "attempt": 1})["text"].strip() == "5 30"
        descriptor = t.call("manifest", {**run, "attempt": 1})
        assert descriptor["admission"] == success["attempts"][0]["admission"]
        destination = tmp_path / "retrieved"
        t.call(
            "get",
            {**run, "attempt": 1, "path": "artifacts/moment.txt"},
            destination=destination,
        )
        assert destination.read_text() == "30"
        with pytest.raises(ValueError, match="unsafe|unexpected|unregistered|absent"):
            t.call(
                "get",
                {**run, "attempt": 1, "path": "../../queue.sqlite3"},
                destination=destination,
            )
        assert destination.read_text() == "30"
        wrong = tmp_path / "wrong-known-hosts"
        wrong.write_text(
            f"[127.0.0.1]:{server.port} "
            + (server.directory / "client.pub").read_text()
        )
        with pytest.raises(SSHUnavailable):
            SSHTransport({**server.profile, "known_hosts": str(wrong)}).call(
                "doctor", {}
            )


@pytest.mark.parametrize(
    "line",
    [
        "SetEnv SYNTHETIC_PROVIDER_API_KEY=non-secret-test-fixture",
        "SendEnv *",
        "SetEnv LC_SYNTHETIC_API_KEY=non-secret-test-fixture",
    ],
)
def test_ssh_refuses_unrecorded_config_environment_before_connect(tmp_path, line):
    if not shutil.which("ssh"):
        pytest.skip("OpenSSH client unavailable")
    profile = tmp_path / "client_config"
    profile.write_text("Host labkit-no-server\n HostName 127.0.0.1\n " + line + "\n")
    transport = SSHTransport(
        {
            "host": "labkit-no-server",
            "root": "/tmp/remote-study",
            "python": "/usr/bin/python3",
            "ssh_config": str(profile),
        }
    )
    with pytest.raises(ValueError, match="SSH profile"):
        transport.call("doctor", {})


def test_log_chunk_boundary_preserves_valid_utf8(tmp_path):
    root = tmp_path / "host"
    folder = root / ".labkit/runs" / ("a" * 32) / "attempts/1"
    folder.mkdir(parents=True)
    raw = b"x" * 65535 + "λ\n".encode()
    (folder / "stdout.log").write_bytes(raw)
    run = {"id": "a" * 32, "attempts": [{"number": 1, "state": "FAILED"}]}
    first = remote_host._logs(root, run, {})
    second = remote_host._logs(root, run, {"offset": first["next_offset"]})
    assert (first["text"] + second["text"]).encode() == raw


def test_host_previews_visibility_against_its_own_queue(tmp_path, monkeypatch):
    root = tmp_path / "host"
    gpu = {
        "uuid": "GPU-physical",
        "name": "unit",
        "index": 0,
        "total_mb": 1024,
        "free_mb": 1024,
        "mig": "Disabled",
        "driver_version": "test",
    }
    monkeypatch.setattr(remote_host.resources, "discover", lambda: [gpu])
    qid = direct(root, "doctor", {})["queue_id"]
    request = config.resource_request({"gpus": 1})
    key = {"queue_id": qid, "request": request}
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "")
    with pytest.raises(remote_host.resources.ResourceUnavailable):
        direct(root, "validate_resources", key)
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", gpu["uuid"])
    reply = direct(root, "validate_resources", key)
    assert reply["preview"]["devices"] == [gpu["uuid"]] and not reply["reservation"]
    with pytest.raises(ValueError):
        direct(
            root, "validate_resources", {**key, "request": {**request, "gpus": True}}
        )
    assert execution.list_runs(root) == []


def test_expired_paid_remote_batch_cannot_enter_scientific_code(tmp_path, monkeypatch):
    root, project = tmp_path / "host", tmp_path / "research"
    monkeypatch.setattr(remote_host, "_start_drainer", lambda *args: None)
    monkeypatch.setattr(remote_host.resources, "discover", lambda: [])
    key = {"queue_id": direct(root, "doctor", {})["queue_id"]}
    req = exercise(project, seeds=(3,))
    f = req["manifest"]["files"][0]
    direct(
        root,
        "put",
        {**key, "sha256": f["sha256"], "size": f["size"]},
        (project / "moment.py").read_bytes(),
    )
    for bad in (False, 0, 10**400, float("nan"), float("inf"), "2027"):
        with pytest.raises(ValueError, match="deadline"):
            direct(root, "submit", {**key, **req, "admit_before": bad})
    until = time.time() + 9
    direct(root, "submit", {**key, **req, "admit_before": until})
    with pytest.raises(ValueError, match="another request"):
        direct(root, "submit", {**key, **req, "admit_before": until + 9})
    monkeypatch.setattr(time, "time", lambda: until + 1)
    rid = req["run_ids"][0]
    with pytest.raises(ValueError, match="expired"):
        direct(
            root,
            "recover",
            {**key, "run_id": rid, "snapshot": req["snapshot"], "admit_before": until},
        )
    blocked = direct(
        root, "status", {**key, "run_id": rid, "snapshot": req["snapshot"]}
    )["run"]
    assert blocked["state"] == "CANCELLED" and blocked["attempts"] == []
    execution.drain(root, batch_id=req["batch_id"])
    assert execution.inspect_run(root, rid)["attempts"] == []


def test_corrupt_live_diagnostics_do_not_block_cancellation(tmp_path, monkeypatch):
    root, study = tmp_path / "host", tmp_path / "research"
    monkeypatch.setattr(remote_host, "_start_drainer", lambda *args: None)
    monkeypatch.setattr(remote_host.resources, "discover", lambda: [])
    source = """import os,time
from pathlib import Path
attempt = Path(os.environ["LABKIT_ATTEMPT_DIR"])
(attempt / 'progress.json').write_text('corrupted sidecar')
(attempt / 'outputs.json').write_text('corrupted catalog')
(attempt / 'ready').touch()
time.sleep(30)
"""
    req = exercise(study, seeds=(23,), script=source)
    key = {"queue_id": direct(root, "doctor", {})["queue_id"]}
    direct(root, "put", {**key, **req["manifest"]["files"][0]}, source.encode())
    direct(root, "submit", {**req, **key})
    rid = req["run_ids"][0]
    with concurrent.futures.ThreadPoolExecutor(1) as pool:
        running = pool.submit(execution.drain, root, batch_id=req["batch_id"])
        try:
            until = time.monotonic() + 10
            while not (execution._attempt_dir(root, rid, 1) / "ready").exists():
                assert time.monotonic() < until
                time.sleep(0.025)
            request = {**key, "run_id": rid, "snapshot": req["snapshot"]}
            observed = direct(root, "status", request)
            assert observed["run"]["state"] == "RUNNING"
            assert observed["diagnostics_error"] and observed["details"]["error"]
            cancelled = direct(root, "cancel", request)
            assert (
                cancelled["run"]["cancel_requested"]
                or cancelled["run"]["state"] == "CANCELLED"
            )
        finally:
            if execution.inspect_run(root, rid)["state"] == "RUNNING":
                execution.cancel(root, rid)
        running.result(timeout=3)
    assert execution.inspect_run(root, rid)["state"] == "CANCELLED"
    with pytest.raises(ValueError):
        direct(root, "manifest", {**request, "attempt": 1})
