"""Different researcher projects targeting one host queue, with simulated GPU inventory."""

from concurrent.futures import ThreadPoolExecutor
import json

import pytest

from labkit import config, execution, remote, remote_host
from .loopback import InProcessHost


def prepare(project, *, gate, seed, devices, slots):
    project.mkdir()
    (project / "probe.py").write_text("""
import os
import time
from pathlib import Path
from labkit import Experiment
with Experiment.from_environment() as e:
    mask=os.environ["CUDA_VISIBLE_DEVICES"].split(",")
    assert mask == e.resources["devices"]
    assert len(set(mask)) == e.config["devices"]
    if e.config["gate"]:
        gate=Path(e.config["gate"])
        (gate / str(e.seed)).touch()
        until=time.monotonic()+15
        while len(list(gate.iterdir()))!=2:
            if time.monotonic()>until:
                raise TimeoutError("concurrent partner failed to enter its allocation")
            time.sleep(0.02)
    e.save_artifact("mask.json", ",".join(mask))
    e.log(metrics={"square":e.seed**2})
""")
    (project / "labkit.profiles.json").write_text(
        json.dumps(
            {
                "test": {
                    "host": "gpu.example.invalid",
                    "root": "/queue",
                    "python": "/venv/bin/python",
                }
            }
        )
    )
    design = config.plan(
        {
            "name": "visibility",
            "entrypoint": "probe.py",
            "metrics": ["square"],
            "seeds": [seed],
            "parameters": {"gate": str(gate) if gate else None, "devices": devices},
            "resources": {"gpus": devices, "slots_per_gpu": slots, "max_parallel": 2},
            "artifacts": ["mask.json"],
        },
        project,
    )
    return remote.prepare(project, design.runs(), backend="ssh", name="test", jobs=2)


@pytest.mark.parametrize("shared", [False, True])
def test_host_assignments_across_independent_controllers(tmp_path, monkeypatch, shared):
    gate = tmp_path / "test-barrier"
    gate.mkdir()
    host = tmp_path / "host"
    slots = 2 if shared else 1
    monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)
    devices = [
        dict(
            index=i,
            uuid=f"GPU-unit-{i}",
            name="simulated",
            free_mb=400,
            total_mb=400,
            utilization=0,
            mig="Disabled",
        )
        for i in range(2)
    ]
    monkeypatch.setattr(remote_host.resources, "discover", lambda: devices)
    monkeypatch.setattr(remote_host, "_start_drainer", lambda *a: None)
    monkeypatch.setattr(remote, "_connection", lambda *a, **kw: InProcessHost(host))

    def run(project, plan):
        remote.send(project, plan["batch_id"])
        execution.drain(host, batch_id=plan["batch_id"], jobs=2)
        rid = plan["run_ids"][0]
        assert remote.sync(project, rid)["state"] == "SUCCEEDED"
        folder = execution._attempt_dir(project, rid, 1)
        return (folder / "artifacts/mask.json").read_text()

    with ThreadPoolExecutor(2) as pool:
        tasks = []
        for seed in (2, 11):
            project = tmp_path / f"research-{seed}"
            job = prepare(project, gate=gate, seed=seed, devices=1, slots=slots)
            tasks.append(pool.submit(run, project, job))
        masks = [task.result() for task in tasks]
    assert len(set(masks)) == (1 if shared else 2)
    project = tmp_path / "both"
    full = prepare(project, gate=None, seed=13, devices=2, slots=1)
    assert run(project, full) == "GPU-unit-0,GPU-unit-1"
