"""Independent fault injection on temporary local project queues and owned subprocesses."""

import os
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from labkit import execution, resources
from labkit.config import load, plan


def _submit(root, source, **kwargs):
    (root / "worker.py").write_text(source)
    design = plan({"name": "review", "entrypoint": "worker.py", **kwargs}, root)
    return execution.submit(root, design.runs())


def _scheduler(project, batch_id, body):
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path(execution.__file__).resolve().parents[1])
    return subprocess.Popen(
        [
            sys.executable,
            "-c",
            "from labkit import execution; from pathlib import Path; "
            "import os, sys; project = Path(sys.argv[1]); batch = sys.argv[2]; " + body,
            str(project),
            batch_id,
        ],
        env=env,
    )


def test_two_schedulers_same_batch(tmp_path):
    source = """
import fcntl, json, os, time
from pathlib import Path
with open('inflight.lock','w') as stream:
    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
    with open('entries','a') as entries:
        entries.write(os.environ['LABKIT_RUN_ID'] + '\\n')
    time.sleep(.10)
"""
    batch = _submit(tmp_path, source, seeds=[1, 2, 3], resources={"max_parallel": 1})
    workers = [
        _scheduler(tmp_path, batch, "execution.drain(project,batch_id=batch,jobs=4)")
        for _ in range(2)
    ]
    try:
        assert all(proc.wait(timeout=45) == 0 for proc in workers)
    finally:
        for proc in workers:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    rows = execution.list_runs(tmp_path, batch)
    assert [r["state"] for r in rows] == ["SUCCEEDED"] * 3
    assert (tmp_path / "entries").read_text().splitlines() == [r["id"] for r in rows]
    assert all(
        len(execution.inspect_run(tmp_path, r["id"])["attempts"]) == 1 for r in rows
    )


def test_claim_rollback_during_worker_start(tmp_path):
    batch = _submit(tmp_path, "open('counter','a').write('x')\n")
    # Simulate scheduler death between fork and durable admission.
    proc = _scheduler(
        tmp_path,
        batch,
        "execution._identity = lambda pid: os._exit(47); "
        "execution._dispatch(project,batch,None,1)",
    )
    assert proc.wait(timeout=20) == 47
    (row,) = execution.list_runs(tmp_path, batch)
    assert row["state"] == "QUEUED"
    execution.drain(tmp_path, batch_id=batch)
    info = execution.inspect_run(tmp_path, row["id"])
    assert info["state"] == "SUCCEEDED"
    assert len(info["attempts"]) == 1
    assert (tmp_path / "counter").read_text() == "x"


def test_recover_killed_supervisor(tmp_path):
    source = "from pathlib import Path\nimport time\nPath('entered').touch()\ntime.sleep(12)\n"
    batch = _submit(tmp_path, source)
    proc = execution._dispatch(tmp_path, batch, None, 1)
    assert proc is not None
    (run,) = execution.list_runs(tmp_path, batch)
    try:
        deadline = time.monotonic() + 15
        while not (tmp_path / "entered").exists():
            assert time.monotonic() < deadline and proc.poll() is None
            time.sleep(0.025)
        (attempt,) = execution.inspect_run(tmp_path, run["id"])["attempts"]
        os.kill(proc.pid, signal.SIGKILL)
        proc.wait(timeout=5)
        assert execution.recover(tmp_path) == [run["id"]]
        info = execution.inspect_run(tmp_path, run["id"])
        assert info["state"] == info["attempts"][0]["state"] == "INTERRUPTED"
        assert not execution._live(attempt["child_pid"], attempt["child_identity"])
        assert execution.recover(tmp_path) == []
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
            execution.recover(tmp_path)


def test_lazy_reservations_cannot_overbook_free_memory(monkeypatch):
    monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)
    device = {
        "index": 0,
        "uuid": "GPU-test",
        "name": "fixture",
        "total_mb": 100,
        "free_mb": 70,
        "utilization": 0,
        "mig": "Disabled",
    }
    request = {
        "gpus": 1,
        "gpu_memory_mb": 45,
        "slots_per_gpu": 2,
        "allow_cpu_fallback": False,
    }
    active = [{"devices": ["GPU-test"], "gpu_memory_mb": 50, "slots_per_gpu": 2}]
    assert resources.allocation(request, [device], active) is None
    assert resources.allocation(request, [device], [])["devices"] == ["GPU-test"]


def test_inspect_detects_divergent_resolved_configuration(tmp_path):
    batch = _submit(tmp_path, "pass", parameters={"coefficient": 0.42})
    (row,) = execution.list_runs(tmp_path, batch)
    db_path = tmp_path / ".labkit" / "queue.sqlite3"
    with sqlite3.connect(db_path) as db:
        db.execute(
            "UPDATE runs SET config = replace(config,'0.42','0.43') WHERE id=?",
            (row["id"],),
        )
    with pytest.raises(ValueError):
        execution.inspect_run(tmp_path, row["id"])


def test_yaml_scientific_notation_and_literal_names(tmp_path):
    (tmp_path / "experiment.py").touch()
    spec = tmp_path / "design.yaml"
    spec.write_text(
        "name: typing\nentrypoint: experiment.py\n"
        "parameters: {step: 1e-4, mask: 012, method: on, enabled: true}\n"
    )
    actual = next(load(spec, tmp_path).runs())["parameters"]
    assert actual == {"step": 1e-4, "mask": 12, "method": "on", "enabled": True}
    assert type(actual["enabled"]) is bool


def test_excluded_snapshot_rejected_before_enqueue(tmp_path):
    (tmp_path / "main.py").touch()
    (tmp_path / "spec.yaml").touch()
    with pytest.raises(ValueError):
        plan(
            {"entrypoint": "main.py", "name": "review", "source_files": ["spec.yaml"]},
            tmp_path,
        )
