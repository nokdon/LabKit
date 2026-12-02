"""A separate client process for each operation against an ephemeral real SSH server."""

import concurrent.futures
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

import pytest

from .loopback import loopback


@pytest.fixture
def lab(tmp_path):
    python = os.environ.get("LABKIT_SSH_TEST_PYTHON")
    if not python or not shutil.which("sshd"):
        pytest.skip(
            "set LABKIT_SSH_TEST_PYTHON to a remote-test interpreter with this candidate installed"
        )
    project = tmp_path / "research"
    project.mkdir()
    with loopback(tmp_path / "sshd", python) as server:
        (project / "labkit.profiles.json").write_text(
            json.dumps({"lab": {**server.profile, "inputs": ["weights.txt"]}})
        )
        (project / "weights.txt").write_text("2 3 5")
        yield project, server


def cli(project, *args, ok=True):
    proc = subprocess.run(
        [sys.executable, "-m", "labkit", "--project", str(project), *args],
        capture_output=True,
        text=True,
        timeout=90,
    )
    if ok:
        assert proc.returncode == 0, (args, proc.stderr, proc.stdout)
        return json.loads(proc.stdout)
    return proc


def settled(project, run):
    deadline = time.monotonic() + 35
    while time.monotonic() < deadline:
        state = cli(project, "remote", "status", run)
        if state["remote_state"] in ("SUCCEEDED", "FAILED", "CANCELLED", "INTERRUPTED"):
            return state
        time.sleep(0.15)
    raise AssertionError("remote job did not settle")


def write_study(project, steps=1):
    (project / "moment.py").write_text("""
import time
from pathlib import Path
from labkit import Experiment
with Experiment.from_environment() as e:
    weights=map(int,Path('weights.txt').read_text().split())
    total=sum((x+e.seed)**2 for x in weights)
    e.log(metrics={'energy':total})
    e.save_checkpoint('seed.txt',str(e.seed))
    e.save_artifact('energy.txt',str(total))
    print(total,flush=True)
    time.sleep(e.config['delay'])
""")
    (project / "study.yaml").write_text(
        json.dumps(
            dict(
                name="moment",
                entrypoint="moment.py",
                seeds=[2, 7],
                resources={"max_parallel": 2},
                parameters={"delay": steps},
                metrics=["energy"],
                artifacts=["energy.txt"],
                checkpoints=["seed.txt"],
                execution={"backend": "ssh", "profile": "lab"},
            )
        )
    )


def test_laptop_disconnect_and_verified_local_analysis(lab):
    project, server = lab
    write_study(project, 0.8)
    dry = cli(project, "run", "study.yaml", "--dry-run")
    assert dry["planned"] == 2 and not (project / ".labkit").exists()
    local = cli(project, "run", "study.yaml", "--backend", "local")
    batch_id = "ac" * 16
    first = cli(project, "run", "study.yaml", "--submission-id", batch_id)
    a, b = first["run_ids"]
    server.stop()
    assert cli(project, "remote", "status", a, ok=False).returncode
    saved = cli(project, "inspect", a)
    assert saved["state"] == "UNKNOWN" and saved["connection"] == "UNREACHABLE"
    # Experiment scripts outlive both original submitting CLI and SSH service.
    time.sleep(1)
    server.start()
    again = cli(project, "run", "study.yaml", "--submission-id", batch_id)
    assert again["run_ids"] == [a, b]
    assert settled(project, a)["state"] == "AWAITING_SYNC"
    partial = cli(project, "remote", "sync", a, "--file", "checkpoints/seed.txt")
    assert cli(project, "verify", a, ok=False).returncode
    assert "seed.txt" in str(partial)
    cli(project, "remote", "sync", a)
    assert cli(
        project,
        "stats",
        batch_id,
        "--method",
        "mean",
        "--metric",
        "energy",
        "--step",
        "0",
        ok=False,
    ).returncode
    assert settled(project, b)["state"] == "AWAITING_SYNC"
    assert cli(
        project,
        "remote",
        "sync",
        a,
        "--attempt",
        "99",
        "--file",
        "checkpoints/seed.txt",
        ok=False,
    ).returncode
    assert cli(project, "inspect", b)["state"] == "AWAITING_SYNC"
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda rid: cli(project, "remote", "sync", rid), [b, b]))
    args = ["--method", "mean", "--metric", "energy", "--step", "0"]
    remote = cli(project, "stats", batch_id, *args)["groups"][0]
    baseline = cli(project, "stats", local["batch_id"], *args)["groups"][0]
    expected = {s: sum((x + s) ** 2 for x in [2, 3, 5]) for s in [2, 7]}
    assert {o["seed"]: o["value"] for o in remote["observations"]} == expected
    assert (
        remote["statistics"]["results"]
        == baseline["statistics"]["results"]
        == {"mean": sum(expected.values()) / 2}
    )
    for rid in (a, b):
        assert cli(project, "verify", rid)["verified"]
        assert len(cli(project, "inspect", rid)["attempts"]) == 1
    # Consolidated evidence remains usable while the host is offline.
    server.stop()
    assert cli(project, "verify", b)["verified"]
    assert cli(project, "logs", b, ok=False).stdout.strip() == str(expected[7])


def test_cancel_host_process_and_never_rerun_locally(lab):
    project, server = lab
    write_study(project, 30)
    spec = json.loads((project / "study.yaml").read_text())
    spec["seeds"] = [2]
    (project / "study.yaml").write_text(json.dumps(spec))
    run = cli(project, "run", "study.yaml")["run_ids"][0]
    until = time.monotonic() + 15
    while time.monotonic() < until:
        if cli(project, "remote", "status", run)["remote_state"] == "RUNNING":
            break
    cli(project, "cancel", run)
    assert settled(project, run)["state"] == "CANCELLED"
    cli(project, "remote", "sync", run)
    assert cli(project, "inspect", run)["state"] == "CANCELLED"
    assert cli(project, "retry", run, ok=False).returncode
