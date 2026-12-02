"""Public CLI checks using exact finite sums in an independent research project."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest


def command(project, *args):
    return subprocess.run(
        [sys.executable, "-m", "labkit", "--project", str(project), *args],
        text=True,
        capture_output=True,
        timeout=30,
    )


def ok(project, *args):
    proc = command(project, *args)
    assert proc.returncode == 0, (proc.stderr, proc.stdout)
    return json.loads(proc.stdout)


def make_study(project):
    project.mkdir(exist_ok=True)
    (project / "sum.py").write_text(
        "from labkit import Experiment\n"
        "with Experiment.from_environment() as e:\n"
        "    n=e.config['n']\n"
        "    value=sum(k*(k+e.seed) for k in range(1,n+1))\n"
        "    e.log(metrics={'moment': value}, step=n)\n"
        "    e.save_artifact('sum.txt',str(value))\n"
        "    print(value)\n"
    )
    (project / "study.yml").write_text(
        "name: finite_moment\nentrypoint: sum.py\nparameters: {n: 16}\nseeds: [3, 7]\n"
        "metrics: [moment]\nartifacts: [sum.txt]\nresources: {max_parallel: 2}\n"
    )


def test_first_experiment_and_restore_ownership(tmp_path):
    project = tmp_path / "study"
    make_study(project)
    design = ok(project, "validate", "study.yml", "--preview")
    assert [r["seed"] for r in design["runs"]] == [3, 7]
    assert not (project / ".labkit").exists()
    batch = ok(project, "run", "study.yml")
    ids = [row["id"] for row in batch["runs"]]
    statistic = (
        "stats",
        batch["batch_id"],
        "--metric",
        "moment",
        "--step",
        "16",
        "--method",
        "mean",
    )
    observations = ok(project, *statistic)["groups"][0]["observations"]
    expected = {s: 16 * 17 * 33 // 6 + s * 16 * 17 // 2 for s in (3, 7)}
    assert {o["seed"]: o["value"] for o in observations} == expected
    assert (
        ok(project, "reproduce", ids[0])["right"]["latest_observed"]["moment"]["value"]
        == expected[3]
    )
    moved = project.rename(tmp_path / "restored")
    for run_id in ids:
        assert ok(moved, "verify", run_id)["verified"]
    # Model a misfiled restore of complete attempt directories. Every per-file
    # checksum remains intact; only the attribution to the seed is incorrect.
    a, b = (
        moved / ".labkit" / "runs" / identifier / "attempts" / "1" for identifier in ids
    )
    parked = a.rename(moved / "held")
    b.rename(a)
    parked.rename(b)
    checked = command(moved, "verify", ids[0])
    summary = command(moved, *statistic)
    assert checked.returncode != 0 and summary.returncode != 0, (
        f"verification rc={checked.returncode}, aggregation rc={summary.returncode}, "
        f"observations={json.loads(summary.stdout)['groups'][0]['observations'] if summary.stdout else None}"
    )
    assert "owner" in checked.stderr.lower() and "owner" in summary.stderr.lower()


def test_mixed_checkpoint_restore_does_not_resume_a_different_seed(tmp_path):
    (tmp_path / "sum.py").write_text(
        "from labkit import Experiment\nwith Experiment.from_environment() as e:\n"
        "    if e.resume_path is None:\n"
        "        e.save_checkpoint('s',str(e.seed))\n"
        "        raise RuntimeError('resume exercise')\n"
        "    e.log(metrics={'saved_seed':int(e.resume_path.read_text())})\n"
    )
    (tmp_path / "study.yml").write_text(
        "name: checkpoints\nentrypoint: sum.py\nseeds: [3,7]\ncheckpoints: [s]\nmetrics: [saved_seed]\n"
    )
    launched = command(tmp_path, "run", "study.yml")
    assert launched.returncode == 1
    ids = [r["id"] for r in json.loads(launched.stdout)["runs"]]
    paths = [tmp_path / ".labkit" / "runs" / k / "attempts" / "1" for k in ids]
    parked = paths[0].rename(tmp_path / "held")
    paths[1].rename(paths[0])
    parked.rename(paths[1])
    retried = command(tmp_path, "retry", ids[0], "--resume", "s")
    assert retried.returncode != 0, (
        "an independently registered checkpoint from another seed was accepted"
    )
    assert len(ok(tmp_path, "inspect", ids[0])["attempts"]) == 1


@pytest.mark.parametrize("damage", ["delete", "replace"])
def test_console_only_evidence_loss(tmp_path, damage):
    (tmp_path / "plain.py").write_text("print(sum(k*k for k in range(1,17)))\n")
    (tmp_path / "study.yml").write_text("name: plain\nentrypoint: plain.py\n")
    run = ok(tmp_path, "run", "study.yml")["runs"][0]["id"]
    stdout = tmp_path / ".labkit" / "runs" / run / "attempts" / "1" / "stdout.log"
    assert stdout.read_bytes() == b"1496\n"
    if damage == "delete":
        stdout.unlink()
    else:
        stdout.write_bytes(b"1497\n")
    verification = command(tmp_path, "verify", run)
    assert verification.returncode != 0, (
        "verified a script after its only scientific output was damaged"
    )
    assert "log" in verification.stderr.lower()


def test_unbound_legacy_record_is_preserved_and_can_seed_a_new_run(tmp_path):
    make_study(tmp_path)
    run = ok(tmp_path, "run", "study.yml")["runs"][0]["id"]
    folder = tmp_path / ".labkit" / "runs" / run / "attempts" / "1"
    path = folder / "verified.json"
    seal = json.loads(path.read_bytes())
    # Match the published release's wire format.
    seal["version"] = 1
    seal.pop("owner")
    seal.pop("logs")
    path.write_text(json.dumps(seal))
    historical = path.read_bytes()
    assert "legacy" in command(tmp_path, "verify", run).stderr.lower()
    replay = ok(tmp_path, "reproduce", run)
    assert replay["parent_run"] == run and replay["state"] == "SUCCEEDED"
    assert "legacy" in replay["comparison_unavailable"].lower()
    assert ok(tmp_path, "verify", replay["run_id"])["verified"]
    assert path.read_bytes() == historical


def test_restore_from_separately_executed_queue_copy(tmp_path):
    import shutil

    original = tmp_path / "original"
    make_study(original)
    design = ok(original, "run", "study.yml", "--enqueue")["batch_id"]
    twin = Path(shutil.copytree(original, tmp_path / "archived"))
    # Simulate the same queued run being executed independently on restore.
    # This second study deliberately uses a different, recorded implementation.
    path = twin / "sum.py"
    path.write_text(path.read_text().replace("value=sum(", "value=1+sum("))
    both = [ok(p, "work", "--batch", design)["runs"][0]["id"] for p in (original, twin)]
    assert both[0] == both[1]
    subdir = Path(".labkit") / "runs" / both[0] / "attempts" / "1"
    assert (original / subdir / "stdout.log").read_text() != (
        twin / subdir / "stdout.log"
    ).read_text()
    (original / subdir).rename(tmp_path / "preserved")
    shutil.copytree(twin / subdir, original / subdir)
    failure = command(original, "verify", both[0])
    assert failure.returncode != 0 and "owner" in failure.stderr.lower()


def test_hash_partition_replay_exposes_inherited_seed(tmp_path, monkeypatch):
    (tmp_path / "partition.py").write_text(
        "from labkit import Experiment\nwith Experiment.from_environment() as e:\n"
        "    e.log(metrics={'bucket':hash('holdout-A')%997})\n"
    )
    (tmp_path / "design.yaml").write_text("name: partition\nentrypoint: partition.py\n")
    monkeypatch.setenv("PYTHONHASHSEED", "13")
    source = ok(tmp_path, "run", "design.yaml")["runs"][0]["id"]
    monkeypatch.setenv("PYTHONHASHSEED", "41")
    replay = ok(tmp_path, "reproduce", source)
    assert replay["environment_diff"]["/execution_variables/PYTHONHASHSEED"] == {
        "left": "13",
        "right": "41",
    }


def test_console_readers_refuse_a_damaged_successful_log(tmp_path):
    from labkit import dashboard

    make_study(tmp_path)
    run = ok(tmp_path, "run", "study.yml")["runs"][0]["id"]
    (tmp_path / ".labkit" / "runs" / run / "attempts" / "1" / "stdout.log").write_bytes(
        b"9999\n"
    )
    response = command(tmp_path, "logs", run)
    assert response.returncode != 0 and not response.stdout
    with pytest.raises(ValueError, match="log checksum"):
        dashboard.run_detail(tmp_path, run)
