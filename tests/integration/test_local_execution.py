import concurrent.futures
import json
import os
import signal
import sqlite3
import subprocess
import sys
import time

import pytest

from labkit import execution as queue
from labkit import resources
from labkit.config import plan


def batch(project, script, **fields):
    (project / "entry.py").write_text(script)
    configs = plan(
        {"name": "probe", "entrypoint": "entry.py", **fields}, project
    ).runs()
    return queue.submit(project, configs)


def wait_until(check, timeout=15):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        result = check()
        if result:
            return result
        time.sleep(0.02)
    raise AssertionError("timed out waiting for local process")


def test_two_drainers_persistent_concurrent_queue(tmp_path):
    b = batch(
        tmp_path,
        "import os,time; print(os.environ['LABKIT_RUN_ID']); time.sleep(0.2)",
        seeds=4,
        resources={"max_parallel": 2},
    )
    assert {r["state"] for r in queue.list_runs(tmp_path)} == {"QUEUED"}
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        futures = [
            pool.submit(queue.drain, tmp_path, batch_id=b, jobs=3) for _ in range(2)
        ]
        for future in futures:
            future.result(timeout=30)
    activity = []
    for r in queue.list_runs(tmp_path):
        info = queue.inspect_run(tmp_path, r["id"])
        (attempt,) = info["attempts"]
        assert r["state"] == "SUCCEEDED" and attempt["exit_code"] == 0
        assert attempt["resources"]["devices"] == []
        folder = tmp_path / ".labkit" / "runs" / r["id"] / "attempts" / "1"
        assert (folder / "stdout.log").read_text().strip() == r["id"]
        assert json.loads((folder / "environment.json").read_text())["dependencies"]
        activity.extend([(attempt["started_at"], 1), (attempt["finished_at"], -1)])
    active = high = 0
    for _, delta in sorted(activity):
        active += delta
        high = max(active, high)
    assert high == 2


def test_timeout_and_explicit_retry(tmp_path):
    # The same frozen timeout applies to the successful replacement interpreter.
    b = batch(tmp_path, "import time; time.sleep(60)", timeout=1.5, retries=1)
    queue.drain(tmp_path, batch_id=b)
    run = queue.list_runs(tmp_path)[0]
    assert run["state"] == "FAILED"
    info = queue.inspect_run(tmp_path, run["id"])
    assert [a["state"] for a in info["attempts"]] == ["FAILED", "FAILED"]
    assert all("timeout" in a["error"] and a["exit_code"] < 0 for a in info["attempts"])
    (tmp_path / "entry.py").write_text("print('restarted')")
    queue.retry(tmp_path, run["id"])
    queue.drain(tmp_path, run_id=run["id"])
    states = [a["state"] for a in queue.inspect_run(tmp_path, run["id"])["attempts"]]
    assert states == ["FAILED", "FAILED", "SUCCEEDED"]
    with pytest.raises(ValueError, match="Cannot retry"):
        queue.retry(tmp_path, run["id"])


def test_cancel_live_and_queued(tmp_path):
    b = batch(
        tmp_path,
        "from pathlib import Path; import time; Path('started').touch(); time.sleep(60)",
        seeds=2,
    )
    first, second = queue.list_runs(tmp_path)
    queue.cancel(tmp_path, second["id"])
    with concurrent.futures.ThreadPoolExecutor(1) as pool:
        future = pool.submit(queue.drain, tmp_path, batch_id=b)
        wait_until((tmp_path / "started").exists)
        queue.cancel(tmp_path, first["id"])
        future.result(timeout=15)
    assert [r["state"] for r in queue.list_runs(tmp_path)] == ["CANCELLED", "CANCELLED"]
    assert not queue.inspect_run(tmp_path, second["id"])["attempts"]
    assert queue.inspect_run(tmp_path, first["id"])["attempts"][0]["exit_code"] < 0


def test_supervisor_sigkill_cleans_group_and_preserves_history(tmp_path):
    b = batch(
        tmp_path,
        "import subprocess,sys,time; from pathlib import Path\n"
        "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)'])\n"
        "Path('childpid').write_text(str(p.pid)); time.sleep(60)",
    )
    run = queue.list_runs(tmp_path)[0]["id"]
    with concurrent.futures.ThreadPoolExecutor(1) as pool:
        future = pool.submit(queue.drain, tmp_path, batch_id=b)
        wait_until((tmp_path / "childpid").exists)
        a = queue.inspect_run(tmp_path, run)["attempts"][0]
        grandchild = int((tmp_path / "childpid").read_text())
        os.kill(a["worker_pid"], signal.SIGKILL)
        future.result(timeout=15)
    assert queue.inspect_run(tmp_path, run)["state"] == "INTERRUPTED"
    assert not queue._session_members(a["child_pid"])
    stat = queue._stat(grandchild)
    assert stat is None or stat[0] == "Z"
    assert queue.recover(tmp_path) == []


def test_drainer_sigkill_keeps_worker_and_claim(tmp_path):
    script = (
        "from pathlib import Path; import time\nPath('begun').touch()\n"
        "while not Path('release').exists(): time.sleep(.02)\nprint('finished')"
    )
    b = batch(tmp_path, script)
    first = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "from pathlib import Path; import sys; from labkit.execution import drain; "
            "drain(Path(sys.argv[1]),batch_id=sys.argv[2])",
            str(tmp_path),
            b,
        ],
        env=queue._python_environment(),
    )
    try:
        wait_until((tmp_path / "begun").exists)
        first.kill()
        first.wait(timeout=5)
        assert not queue.recover(tmp_path)
    finally:
        (tmp_path / "release").touch()
        if first.poll() is None:
            first.kill()
            first.wait()
    queue.drain(tmp_path, batch_id=b)
    run = queue.list_runs(tmp_path)[0]
    assert (
        run["state"] == "SUCCEEDED"
        and len(queue.inspect_run(tmp_path, run["id"])["attempts"]) == 1
    )


def test_script_returning_before_subprocess_finishes_fails(tmp_path):
    b = batch(
        tmp_path,
        "import subprocess,sys\nsubprocess.Popen([sys.executable,'-c','import time;time.sleep(60)'])",
    )
    queue.drain(tmp_path, batch_id=b)
    run = queue.list_runs(tmp_path)[0]
    assert run["state"] == "FAILED" and "live subprocesses" in run["error"]


def test_failed_gpu_request_and_explicit_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(resources, "discover", lambda: [])
    script = "import os; print(os.environ['CUDA_VISIBLE_DEVICES'])"
    a = batch(tmp_path, script, resources={"gpus": 1})
    b = batch(tmp_path, script, resources={"gpus": 1, "allow_cpu_fallback": True})
    queue.drain(tmp_path, jobs=2)
    first, second = queue.list_runs(tmp_path)
    assert (
        first["batch_id"] == a
        and first["state"] == "FAILED"
        and "eligible" in first["error"]
    )
    (attempt,) = queue.inspect_run(tmp_path, second["id"])["attempts"]
    assert second["batch_id"] == b and second["state"] == "SUCCEEDED"
    assert attempt["resources"]["cpu_fallback"] and not attempt["resources"]["devices"]


def test_mock_multi_gpu_child_visibility(tmp_path, monkeypatch):
    monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)
    monkeypatch.setattr(
        resources,
        "discover",
        lambda: [
            dict(
                index=i,
                uuid=f"GPU-unit-{i}",
                name="mock",
                free_mb=100,
                total_mb=100,
                utilization=0,
                mig="Disabled",
            )
            for i in range(2)
        ],
    )
    b = batch(
        tmp_path,
        "import os; print(os.environ['CUDA_VISIBLE_DEVICES'])",
        resources={"gpus": 2},
    )
    queue.drain(tmp_path, batch_id=b)
    row = queue.list_runs(tmp_path)[0]
    assert row["state"] == "SUCCEEDED"
    out = tmp_path / ".labkit" / "runs" / row["id"] / "attempts" / "1" / "stdout.log"
    assert out.read_text().strip() == "GPU-unit-0,GPU-unit-1"


def test_invalid_transition_rollback_and_missing_outputs(tmp_path):
    b = batch(tmp_path, "pass", metrics=["must_exist"])
    row = queue.list_runs(tmp_path)[0]
    with (
        pytest.raises(sqlite3.IntegrityError, match="transition"),
        queue._connection(tmp_path, write=True) as db,
    ):
        db.execute("UPDATE runs SET state='SUCCEEDED' WHERE id=?", (row["id"],))
    queue.drain(tmp_path, batch_id=b)
    row = queue.list_runs(tmp_path)[0]
    assert row["state"] == "FAILED" and "missing declared metrics" in row["error"]


def test_retry_selected_checkpoint_requires_valid_content(tmp_path):
    script = """from labkit import Experiment
with Experiment.from_environment() as exp:
    if exp.resume_path is None:
        exp.save_checkpoint("state", b"step 5")
        raise RuntimeError("planned stop")
    assert exp.resume_path.read_bytes() == b"step 5"
"""
    b = batch(tmp_path, script, checkpoints=["state"])
    queue.drain(tmp_path, batch_id=b)
    run = queue.list_runs(tmp_path)[0]["id"]
    with pytest.raises(ValueError, match="No registered checkpoint"):
        queue.retry(tmp_path, run, resume="other")
    queue.retry(tmp_path, run, resume="state")
    queue.drain(tmp_path, run_id=run)
    assert [a["state"] for a in queue.inspect_run(tmp_path, run)["attempts"]] == [
        "FAILED",
        "SUCCEEDED",
    ]


def test_invalid_resolved_input_cannot_poison_queue(tmp_path):
    (tmp_path / "main.py").touch()
    good = next(plan({"name": "valid", "entrypoint": "main.py"}, tmp_path).runs())
    invalid = {**good, "resources": {"gpus": 1}}
    queue.initialize(tmp_path)
    with pytest.raises(ValueError, match="resolved"):
        queue.submit(tmp_path, [good, invalid])
    assert not queue.list_runs(tmp_path)
    assert not list((tmp_path / ".labkit" / "runs").iterdir())
    queue.submit(tmp_path, [good])
    queue.drain(tmp_path)
    assert queue.list_runs(tmp_path)[0]["state"] == "SUCCEEDED"


def test_concurrent_first_open(tmp_path):
    from threading import Barrier

    start = Barrier(8)

    def initialize_once():
        start.wait(timeout=10)
        queue.initialize(tmp_path)
        return queue.list_runs(tmp_path)

    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        checks = [pool.submit(initialize_once) for _ in range(8)]
        assert all(f.result(timeout=15) == [] for f in checks)


def test_timeout_shorter_than_poll_period(tmp_path):
    b = batch(tmp_path, "import time; time.sleep(.025)", timeout=0.005)
    queue.drain(tmp_path, batch_id=b)
    run = queue.list_runs(tmp_path)[0]
    assert run["state"] == "FAILED" and "timeout" in run["error"]


def test_conflicting_batch_concurrency_limits_fail_preflight(tmp_path):
    (tmp_path / "main.py").touch()
    spec = {"name": "mixed", "entrypoint": "main.py"}
    first = next(plan(spec, tmp_path).runs())
    second = next(
        plan({**spec, "resources": {"max_parallel": 3}, "seeds": [1]}, tmp_path).runs()
    )
    with pytest.raises(ValueError, match="must agree"):
        queue.submit(tmp_path, [first, second])
    assert not (tmp_path / ".labkit").exists()
