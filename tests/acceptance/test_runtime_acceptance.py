"""Release-acceptance experiments in disposable researcher projects on Linux."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from labkit import execution
from labkit.config import plan


def _queue(project, source, **settings):
    (project / "entry.py").write_text(source)
    design = plan(
        {"name": "local-check", "entrypoint": "entry.py", **settings}, project
    )
    return execution.submit(project, design.runs())


def _last(project, batch):
    (row,) = execution.list_runs(project, batch)
    return execution.inspect_run(project, row["id"])


def test_failed_if_managed_session_has_live_helper_group(tmp_path):
    # A launcher gives a helper its own process group to control its signals.
    # Both processes remain in the attempt's session. A successful attempt must
    # not release resources while this ordinary non-detached child is working.
    batch = _queue(
        tmp_path,
        """
import os, subprocess, sys
from pathlib import Path
p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"], process_group=0)
Path("child.json").write_text(str(p.pid))
""",
    )
    try:
        execution.drain(tmp_path, batch_id=batch)
        pid = int((tmp_path / "child.json").read_text())
        record = _last(tmp_path, batch)
        state = execution._stat(pid)
        assert (record["state"], bool(state and state[0] != "Z")) == ("FAILED", False)
    finally:
        if (tmp_path / "child.json").exists():
            pid = int((tmp_path / "child.json").read_text())
            try:
                if os.getsid(pid) == _last(tmp_path, batch)["attempts"][0]["child_pid"]:
                    os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def test_reproduction_executes_snapshotted_imports_after_same_second_edit(tmp_path):
    helper = tmp_path / "coefficient.py"
    source = "from coefficient import gain\nfrom labkit import Experiment\nwith Experiment.from_environment() as e: e.log(step=0, metrics={'result':gain*6})\n"
    first_source = "gain = 2\n"
    second_source = "gain = 3\n"
    helper.write_text(first_source)
    # Ordinary timestamp pyc created by a user's interactive session before running LabKit.
    import py_compile

    py_compile.compile(
        str(helper),
        doraise=True,
        invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP,
    )
    timestamp = helper.stat().st_mtime_ns
    batch = _queue(
        tmp_path, source, source_files=["coefficient.py"], metrics=["result"]
    )
    execution.drain(tmp_path, batch_id=batch)
    original = _last(tmp_path, batch)
    assert original["state"] == "SUCCEEDED"
    helper.write_text(second_source)
    os.utime(helper, ns=(timestamp, timestamp))
    replay = execution.submit(tmp_path, [original["config"]], parent_run=original["id"])
    execution.drain(tmp_path, batch_id=replay)
    child = _last(tmp_path, replay)
    folder = tmp_path / ".labkit" / "runs" / child["id"] / "attempts/1"
    assert child["state"] == "SUCCEEDED"
    assert (
        json.loads((folder / "environment.json").read_bytes())["source"]["files"][
            "coefficient.py"
        ]["utf8"]
        == second_source
    )
    assert (
        json.loads((folder / "metrics.jsonl").read_bytes())["metrics"]["result"] == 18
    )


def test_research_python_initialization_occurs_once(tmp_path):
    # This models a project-local profiler installed with sitecustomize.
    hooks = tmp_path / "profiling"
    hooks.mkdir()
    (hooks / "sitecustomize.py").write_text("""
import os
from pathlib import Path
attempt = Path(os.environ["LABKIT_ATTEMPT_DIR"])
with (attempt / "profiled_interpreters").open("a") as out:
    print(os.getpid(), file=out)
""")
    batch = _queue(
        tmp_path,
        """
import json, os
from pathlib import Path
attempt = Path(os.environ["LABKIT_ATTEMPT_DIR"])
markers = (attempt / "profiled_interpreters").read_text().splitlines()
with (attempt / "metrics.jsonl").open("w") as out:
    print(json.dumps({"step": 0, "metrics": {"profiled_interpreters": len(markers)}}), file=out)
""",
        env={"PYTHONPATH": str(hooks)},
        metrics=["profiled_interpreters"],
    )
    execution.drain(tmp_path, batch_id=batch)
    run = _last(tmp_path, batch)
    assert run["state"] == "SUCCEEDED"
    folder = tmp_path / ".labkit" / "runs" / run["id"] / "attempts/1"
    assert (folder / "profiled_interpreters").read_text().splitlines() == [
        str(run["attempts"][0]["child_pid"])
    ]


def test_supervisor_dies_after_receipt_two_recoverers_retry_once(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    batch = _queue(
        tmp_path,
        """
from labkit import Experiment
with Experiment.from_environment() as exp:
    exp.log(metrics={"square": exp.seed**2}, step=0)
""",
        seeds=[7],
        metrics=["square"],
    )
    delegate = subprocess.Popen
    fault = """
from labkit import worker, tracking
from pathlib import Path
import os, sys
finalize = tracking.finalize_outputs
def abort_after_publication(*args, **kwargs):
    finalize(*args, **kwargs)
    os._exit(87)
tracking.finalize_outputs = abort_after_publication
worker.supervise(Path(sys.argv[1]), sys.argv[2], int(sys.argv[3]))
"""

    def dispatch_with_fault(args, **options):
        assert args[1:3] == ["-m", "labkit.worker"]
        return delegate([args[0], "-c", fault, *args[3:]], **options)

    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "Popen", dispatch_with_fault)
        supervisor = execution._dispatch(tmp_path, batch, None, 1)
    assert supervisor.wait(timeout=15) == 87
    unfinished = _last(tmp_path, batch)
    first = tmp_path / ".labkit" / "runs" / unfinished["id"] / "attempts/1"
    assert (first / "verified.json").is_file()
    assert unfinished["state"] == "RUNNING"
    receipt = (first / "verified.json").read_bytes()
    with ThreadPoolExecutor(2) as pool:
        changes = list(pool.map(execution.recover, [tmp_path, tmp_path]))
    assert sorted(changes) == [[], [unfinished["id"]]]
    assert _last(tmp_path, batch)["state"] == "INTERRUPTED"
    execution.retry(tmp_path, unfinished["id"])
    execution.drain(tmp_path, batch_id=batch)
    recovered = _last(tmp_path, batch)
    assert [a["state"] for a in recovered["attempts"]] == ["INTERRUPTED", "SUCCEEDED"]
    assert (first / "verified.json").read_bytes() == receipt
    assert (
        json.loads((first.parent / "2/metrics.jsonl").read_bytes())["metrics"]["square"]
        == 49
    )


def test_parallel_readonly_project_module_and_attempt_scratch(tmp_path):
    source = "from coefficient import gain\nfrom labkit import Experiment\nwith Experiment.from_environment() as e:\n    p = e.attempt_dir / 'value.bin'\n    p.write_text(str(gain * e.seed))\n    e.register_artifact('datum', p)\n"
    helper = tmp_path / "coefficient.py"
    helper.write_text("gain = 7\n")
    helper.chmod(0o444)
    batch = _queue(
        tmp_path,
        source,
        source_files=["coefficient.py"],
        artifacts=["datum"],
        resources={"max_parallel": 3},
        seeds=[2, 3, 5],
    )
    execution.drain(tmp_path, batch_id=batch, jobs=3)
    for row in execution.list_runs(tmp_path, batch):
        assert row["state"] == "SUCCEEDED"
        folder = tmp_path / ".labkit" / "runs" / row["id"] / "attempts/1"
        assert (folder / "artifacts/datum").read_text() == str(7 * row["seed"])


def test_recovery_drains_second_group_and_leaves_other_session_untouched(tmp_path):
    source = """
import subprocess, sys, time
from pathlib import Path
helper = "import os, signal, time; from pathlib import Path; signal.signal(signal.SIGTERM, signal.SIG_IGN); Path('helper.pid').write_text(str(os.getpid())); time.sleep(20)"
subprocess.Popen([sys.executable, "-c", helper], process_group=0)
time.sleep(20)
"""
    batch = _queue(tmp_path, source)
    control = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(20)"], start_new_session=True
    )
    supervisor = execution._dispatch(tmp_path, batch, None, 1)
    marker = tmp_path / "helper.pid"
    try:
        until = time.monotonic() + 10
        while not marker.is_file() or not marker.read_text():
            assert time.monotonic() < until and supervisor.poll() is None
            time.sleep(0.02)
        helper_pid = int(marker.read_text())
        record = _last(tmp_path, batch)
        sid = record["attempts"][0]["child_pid"]
        assert os.getsid(helper_pid) == sid
        assert os.getpgid(helper_pid) == helper_pid != sid
        supervisor.kill()
        supervisor.wait(timeout=3)
        assert execution.recover(tmp_path) == [record["id"]]
        assert execution.recover(tmp_path) == []
        stat = execution._stat(helper_pid)
        assert _last(tmp_path, batch)["state"] == "INTERRUPTED"
        assert not stat or stat[0] == "Z"
        assert control.poll() is None
    finally:
        if supervisor.poll() is None:
            supervisor.kill()
            supervisor.wait(timeout=3)
        if marker.is_file() and marker.read_text():
            pid = int(marker.read_text())
            try:
                if os.getsid(pid) == _last(tmp_path, batch)["attempts"][0]["child_pid"]:
                    os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        control.terminate()
        control.wait(timeout=3)


def test_snapshot_rejects_conflicting_explicit_cache_location(tmp_path):
    import pytest
    from labkit.config import ConfigError

    with pytest.raises(ConfigError, match="PYTHONPYCACHEPREFIX"):
        _queue(
            tmp_path,
            "pass",
            source_files=["entry.py"],
            env={"PYTHONPYCACHEPREFIX": "my-cache"},
        )
    assert not (tmp_path / ".labkit").exists()


def test_two_gpu_job_waits_while_independent_batches_hold_each_device(
    tmp_path, monkeypatch
):
    """Mock only discovery. Real workers independently lock their assigned devices."""
    from concurrent.futures import ThreadPoolExecutor
    from labkit import resources

    monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)
    monkeypatch.setattr(
        resources,
        "discover",
        lambda: [
            {
                "index": i,
                "uuid": f"GPU-sim-{i}",
                "name": "synthetic",
                "driver_version": "test",
                "free_mb": 100,
                "total_mb": 100,
                "utilization": 0,
                "mig": "Disabled",
            }
            for i in range(2)
        ],
    )
    script = """
import fcntl, os, time
from pathlib import Path
from labkit import Experiment
with Experiment.from_environment() as e:
    locks = []
    devices = os.environ["CUDA_VISIBLE_DEVICES"].split(",")
    assert len(set(devices)) == len(devices) == e.resources["gpus"]
    for device in sorted(devices):
        handle = open(device + ".lock", "a")
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        locks.append(handle)
    if len(devices) == 1:
        Path("holding-" + str(e.seed)).touch()
        until = time.monotonic() + 10
        while not Path("release").exists():
            assert time.monotonic() < until
            time.sleep(.02)
    e.log(metrics={"devices":len(devices)}, step=0)
"""
    single = {"gpus": 1, "gpu_memory_mb": 30, "max_parallel": 2}
    one = _queue(tmp_path, script, resources=single, seeds=[1], metrics=["devices"])
    two = _queue(tmp_path, script, resources=single, seeds=[2], metrics=["devices"])
    both = _queue(
        tmp_path,
        script,
        resources={**single, "gpus": 2},
        seeds=[3],
        metrics=["devices"],
    )
    with ThreadPoolExecutor(3) as pool:
        holds = [
            pool.submit(execution.drain, tmp_path, batch_id=b, jobs=3)
            for b in (one, two)
        ]
        try:
            until = time.monotonic() + 10
            while not all((tmp_path / f"holding-{s}").is_file() for s in (1, 2)):
                assert time.monotonic() < until
                time.sleep(0.02)
            # Directly observe contention with two existing claims. No child launch
            # or partial claim may have been published for this all-device job.
            assert execution._dispatch(tmp_path, both, None, 3) is None
            assert _last(tmp_path, both)["state"] == "QUEUED"
            assert not _last(tmp_path, both)["attempts"]
        finally:
            (tmp_path / "release").touch()
        for future in holds:
            future.result(timeout=15)
    execution.drain(tmp_path, batch_id=both, jobs=3)
    records = [_last(tmp_path, b) for b in (one, two, both)]
    assert [r["state"] for r in records] == ["SUCCEEDED"] * 3
    claims = [set(r["attempts"][0]["resources"]["devices"]) for r in records]
    assert claims[0].isdisjoint(claims[1]) and claims[0] | claims[1] == claims[2]
