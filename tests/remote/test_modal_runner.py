"""Actual local workers and filesystem Volume fixtures, with no Modal API connection."""

import json
import shutil
import uuid

import pytest

from labkit import config, execution, modal_runner, remote_evidence, snapshots


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    monkeypatch.setenv("MODAL_SANDBOX_ID", "sb-actualfixture")
    monkeypatch.setenv("MODAL_IMAGE_ID", "im-test")
    study = tmp_path / "study"
    study.mkdir()
    volume = tmp_path / "v2"
    batch = uuid.uuid4().hex
    ids = [uuid.uuid4().hex, uuid.uuid4().hex]
    prefix = volume / "labkit" / batch
    marker = prefix / "runs" / ids[0] / "descriptor.json"
    (study / "calc.py").write_text("""
from pathlib import Path
import time
from labkit import Experiment
with Experiment.from_environment() as e:
    n = e.seed
    total = sum(i**3 for i in range(1, n+1))
    e.save_checkpoint('seed.txt', str(n))
    if n == 19:
        until = time.monotonic() + 8
        while not Path(e.config['signal']).exists():
            assert time.monotonic() < until, "first run was not exported incrementally"
            time.sleep(.025)
        raise ArithmeticError('researcher fixture failure')
    print('x' * 65535 + 'λ')
    e.log(metrics={'cube_sum': total}, step=0)
    e.save_artifact('cube.txt', str(total))
""")
    cfgs = list(
        config.plan(
            {
                "name": "cubes",
                "entrypoint": "calc.py",
                "seeds": [17, 19],
                "parameters": {"signal": str(marker)},
                "metrics": ["cube_sum"],
                "artifacts": ["cube.txt"],
                "resources": {"max_parallel": 2},
            },
            study,
        ).runs()
    )
    manifest = snapshots.build(study, cfgs)
    plan = dict(
        batch_id=batch,
        run_ids=ids,
        snapshot=snapshots.digest(manifest),
        manifest=manifest,
        jobs=2,
        queue_id=uuid.uuid4().hex,
        image_id="im-test",
        volume_id="vo-test",
        app_id="ap-test",
        timeout=30,
        gpu=None,
        cpu=1,
        memory_mib=256,
    )
    (prefix / "inputs").mkdir(parents=True)
    (prefix / "plan.json").write_text(json.dumps(plan))
    for f in manifest["files"]:
        shutil.copyfile(study / f["path"], prefix / "inputs" / f["sha256"])
    return volume, prefix, plan


def test_sandbox_runner_exports_existing_receipts_and_partial_failures_incrementally(
    tmp_path, prepared
):
    volume, prefix, plan = prepared
    calls = []

    def commit():
        markers = list((prefix / "runs").glob("*/descriptor.json"))
        calls.append(set(x.parent.name for x in markers))
        for marker in markers:
            for d in json.loads(marker.read_text())["descriptors"]:
                for f in d["files"]:
                    snapshots.check_bytes(
                        prefix / "results" / f["sha256"], f["sha256"], f["size"]
                    )

    result = modal_runner.run(
        volume,
        plan["batch_id"],
        scratch=tmp_path / "work",
        plan_sha256=snapshots.digest(plan),
        commit=commit,
    )
    a, b = plan["run_ids"]
    assert result == 1 and calls == [set(), set(), {a}, {a}, {a, b}]
    laptop = tmp_path / "laptop"
    for idx, rid in enumerate((a, b)):
        descriptor = json.loads((prefix / "runs" / rid / "descriptor.json").read_text())
        assert (
            descriptor["sandbox_id"] == "sb-actualfixture"
            and descriptor["image_id"] == "im-test"
        )
        assert (
            descriptor["plan_sha256"] == snapshots.digest(plan)
            and descriptor["queue_id"] == plan["queue_id"]
        )
        files = {
            (d["attempt"], f["path"]): f
            for d in descriptor["descriptors"]
            for f in d["files"]
        }
        receipt = remote_evidence.sync(
            laptop,
            run_id=rid,
            batch_id=plan["batch_id"],
            config=plan["manifest"]["configs"][idx],
            snapshot=plan["snapshot"],
            run=descriptor["run"],
            descriptors=descriptor["descriptors"],
            fetch=lambda n, p, out: shutil.copyfile(
                prefix / "results" / files[n, p]["sha256"], out
            ),
        )
        assert receipt["state"] == ("SUCCEEDED", "FAILED")[idx]
        assert remote_evidence.verify_import(laptop, rid)["admissions"] == [
            descriptor["run"]["attempts"][0]["admission"]
        ]
        evidence = execution._attempt_dir(laptop, rid, 1)
        assert json.loads((evidence / "environment.json").read_text())[
            "modal_runtime"
        ] == {
            "sandbox_id": "sb-actualfixture",
            "image_id": "im-test",
        }
        assert int((evidence / "checkpoints/seed.txt").read_text()) == (17, 19)[idx]
        if idx == 0:
            assert (
                int((evidence / "artifacts/cube.txt").read_text())
                == (17 * 18 // 2) ** 2
            )
        else:
            assert (
                "ArithmeticError: researcher fixture failure"
                in (evidence / "stderr.log").read_text()
            )
    with pytest.raises(ValueError, match="existing durable"):
        modal_runner.run(
            volume,
            plan["batch_id"],
            scratch=tmp_path / "restart",
            plan_sha256=snapshots.digest(plan),
            commit=commit,
        )


@pytest.mark.parametrize("damage", ["plan", "input"])
def test_sandbox_runner_checks_input_and_requested_plan_before_admission(
    tmp_path, prepared, damage
):
    volume, prefix, plan = prepared
    digest = snapshots.digest(plan)
    if damage == "plan":
        plan["run_ids"].reverse()
        (prefix / "plan.json").write_text(json.dumps(plan))
    else:
        blob = next((prefix / "inputs").iterdir())
        blob.write_bytes(blob.read_bytes()[:-2])
    with pytest.raises(ValueError, match="digest|SHA-256"):
        modal_runner.run(
            volume,
            plan["batch_id"],
            scratch=tmp_path / "work",
            plan_sha256=digest,
            commit=lambda: pytest.fail("bad bytes must not be committed"),
        )
    assert not (prefix / "runner-started.json").exists()


@pytest.mark.parametrize(
    "key,value",
    [
        ("MODAL_SANDBOX_ID", ""),
        ("MODAL_SANDBOX_ID", "bad"),
        ("MODAL_IMAGE_ID", "im-another"),
    ],
)
def test_sandbox_runner_rejects_missing_or_mismatched_runtime_identity(
    tmp_path, prepared, monkeypatch, key, value
):
    volume, prefix, plan = prepared
    monkeypatch.setenv(key, value)
    with pytest.raises(ValueError, match="provider runtime"):
        modal_runner.run(
            volume,
            plan["batch_id"],
            scratch=tmp_path / "work",
            plan_sha256=snapshots.digest(plan),
            commit=lambda: pytest.fail("wrong runtime identity must not admit work"),
        )
    assert not (prefix / "runner-started.json").exists()


def test_payload_commit_error_leaves_no_completion_marker(tmp_path, prepared):
    volume, prefix, plan = prepared
    commits = []

    def fail_before_marker():
        commits.append(None)
        if len(commits) > 1:
            raise OSError("Volume v2 commit unavailable")

    with pytest.raises(OSError, match="commit unavailable"):
        modal_runner.run(
            volume,
            plan["batch_id"],
            scratch=tmp_path / "work",
            plan_sha256=snapshots.digest(plan),
            commit=fail_before_marker,
        )
    assert (prefix / "runner-started.json").exists()
    assert not list((prefix / "runs").glob("*/descriptor.json"))
    assert not list(volume.rglob("*.sqlite3"))
