"""Release acceptance on actual local processes and authenticated loopback OpenSSH."""

import argparse
import json
from importlib.metadata import version
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

import yaml

from labkit import execution, remote, remote_evidence, tracking
from loopback import loopback

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
SEEDS = (3, 11)
# Use the closed form independently of the workload's torch.arange().square().sum().
EXPECTED = {s: 16 * 17 * 33 // 6 + s * 16 * 17 + 16 * s**2 for s in SEEDS}


def cli(project, *args, success=True):
    proc = subprocess.run(
        [sys.executable, "-m", "labkit", "--project", str(project), *args],
        capture_output=True,
        text=True,
        timeout=180,
    )
    if (proc.returncode == 0) != success:
        raise RuntimeError(
            f"labkit {' '.join(args)} returned unexpected exit code {proc.returncode}: "
            f"{proc.stderr}\n{proc.stdout}"
        )
    return json.loads(proc.stdout) if proc.stdout.strip() else None


def study(project, device, seeds=SEEDS):
    dest = project / "examples"
    dest.mkdir(parents=True)
    shutil.copyfile(EXAMPLES / "acceptance_gpu.py", dest / "acceptance_gpu.py")
    spec = yaml.safe_load((EXAMPLES / "acceptance_gpu.yaml").read_text())
    assert spec["seeds"] == list(SEEDS)
    spec["seeds"] = list(seeds)
    spec["resources"]["gpus"] = int(device == "cuda")
    (project / "study.yaml").write_text(yaml.safe_dump(spec))
    preview = cli(project, "validate", "study.yaml", "--preview")
    assert [r["seed"] for r in preview["runs"]] == list(seeds)


def reject_overflow(project):
    seed = 2**31
    expected = 1496 + 272 * seed + 16 * seed**2
    assert expected == 73786976878953760216
    study(project, "cpu", seeds=[seed])
    failed = cli(project, "run", "study.yaml", success=False)
    (row,) = failed["runs"]
    run = execution.inspect_run(project, row["id"])
    (attempt,) = run["attempts"]
    folder = execution._attempt_dir(project, row["id"], 1)
    reason = "the exact sum of squares exceeds the torch.int64 range"
    assert run["state"] == "FAILED" and attempt["exit_code"] != 0
    assert reason in (folder / "stderr.log").read_text()
    assert not tracking.inventory(folder, require_owner=True)
    assert not list(tracking.read_metrics(folder))
    return {
        "run_id": row["id"],
        "seed": seed,
        "exact_sum": str(expected),
        "state": "FAILED",
        "reason": reason,
    }


def verified(project, rid, device, backend):
    run = execution.inspect_run(project, rid)
    seed = run["seed"]
    (attempt,) = run["attempts"]
    assert run["state"] == "SUCCEEDED" and attempt["exit_code"] == 0
    assert attempt["number"] == 1 and not attempt["resources"]["cpu_fallback"]
    assert cli(project, "verify", rid)["verified"]
    folder = execution._attempt_dir(project, rid, 1)
    records = tracking.inventory(folder, verified=True, require_owner=True)
    checkpoint = tracking.checkpoint_path(folder, "state.json")
    assert json.loads(checkpoint.read_text()) == {
        "completed_terms": 16,
        "run_id": rid,
        "seed": seed,
        "sum_squares": EXPECTED[seed],
    }
    artifact = json.loads((folder / "artifacts/result.json").read_text())
    assert tracking.read_sidecar(folder, "metadata.json", verified=True) == artifact
    assert cli(project, "logs", rid) == artifact
    assert artifact["framework"] == "PyTorch" and artifact["dtype"] == "torch.int64"
    assert (
        artifact["run_id"],
        artifact["seed"],
        artifact["terms"],
        artifact["result"],
    ) == (rid, seed, 16, EXPECTED[seed])
    assert artifact["device"] == ("cuda:0" if device == "cuda" else "cpu")
    assert attempt["resources"]["devices"] == (
        [artifact["gpu_uuid"]] if device == "cuda" else []
    )
    if device == "cuda":
        assert artifact["gpu_uuid"].startswith("GPU-")
    else:
        assert artifact["gpu_uuid"] is None
    assert list(tracking.read_metrics(folder, verified=True)) == [
        {"step": 16, "metrics": {"seed": seed, "sum_squares": EXPECTED[seed]}}
    ]
    admission = execution.attempt_binding(project, rid, 1)
    if backend == "ssh":
        assert remote_evidence.verify_import(project, rid)["admissions"] == [admission]
    return {**artifact, "admission": admission, "registered_outputs": records}


def ssh_study(project, python):
    with tempfile.TemporaryDirectory(prefix="labkit-final-ssh-") as directory:
        with loopback(Path(directory) / "sshd", python) as server:
            (project / "labkit.profiles.json").write_text(
                json.dumps({"loopback": server.profile})
            )
            submit = cli(
                project,
                "run",
                "study.yaml",
                "--backend",
                "ssh",
                "--profile",
                "loopback",
                "--jobs",
                "1",
            )
            ids = submit["run_ids"]
            server.stop()
            # This host-side observation is specific to the disposable loopback fixture.
            host = Path(server.profile["root"])
            assert any(
                r["state"] in {"RUNNING", "QUEUED"}
                for r in execution.list_runs(host, submit["batch_id"])
            )
            cli(project, "remote", "status", ids[0], success=False)
            saved = cli(project, "inspect", ids[0])
            assert saved["connection"] == "UNREACHABLE" and saved["state"] == "UNKNOWN"
            until = time.monotonic() + 180
            while True:
                rows = execution.list_runs(host, submit["batch_id"])
                if all(r["state"] in remote.TERMINAL for r in rows):
                    break
                if time.monotonic() > until:
                    raise TimeoutError(
                        "experiments did not finish during disconnection"
                    )
                time.sleep(0.1)
            assert all(r["state"] == "SUCCEEDED" for r in rows), rows
            server.start()
            cli(project, "remote", "recover", submit["batch_id"])
            for rid, seed in zip(ids, SEEDS, strict=True):
                assert cli(project, "remote", "status", rid)["state"] == "AWAITING_SYNC"
                assert cli(project, "logs", rid)["result"] == EXPECTED[seed]
                partial = cli(
                    project,
                    "remote",
                    "sync",
                    rid,
                    "--attempt",
                    "1",
                    "--file",
                    "checkpoints/state.json",
                )
                (selected,) = partial["paths"]
                assert json.loads(Path(selected).read_text())["seed"] == seed
                assert partial["scope"] == "selected"
                cli(project, "remote", "sync", rid)
                original = cli(project, "inspect", rid)["attempts"]
                cli(project, "remote", "sync", rid)
                assert cli(project, "inspect", rid)["attempts"] == original
            # The host, remote scratch and ephemeral keys disappear on fixture teardown.
            return submit["batch_id"], ids


def exercise(project, *, devices, backends, remote_python):
    if not __debug__:
        raise RuntimeError("run acceptance with Python assertions enabled")
    project.mkdir(mode=0o700, parents=True, exist_ok=True)
    if any(project.iterdir()):
        raise ValueError("use an empty disposable project directory")
    result = {
        "labkit": version("labkit-workbench"),
        "python": sys.version.split()[0],
        "oracle": EXPECTED,
        "cases": [],
    }
    evidence = project / "acceptance-evidence.json"
    result["overflow_regression"] = reject_overflow(project / "overflow-cpu")
    tracking.write_json(evidence, result)
    for backend in backends:
        for device in devices:
            case = project / f"{backend}-{device}"
            study(case, device)
            if backend == "local":
                submit = cli(case, "run", "study.yaml", "--jobs", "1")
                batch = submit["batch_id"]
                ids = [r["id"] for r in submit["runs"]]
            else:
                batch, ids = ssh_study(case, remote_python)
            values = [verified(case, rid, device, backend) for rid in ids]
            assert [v["seed"] for v in values] == list(SEEDS)
            result["cases"].append(
                {
                    "backend": backend,
                    "device": device,
                    "batch_id": batch,
                    "verified_after_host_removal": backend == "ssh",
                    "runs": values,
                }
            )
            tracking.write_json(evidence, result)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--project", type=Path, required=True, help="new or empty evidence directory"
    )
    parser.add_argument("--backend", choices=["local", "ssh", "all"], default="all")
    parser.add_argument("--device", choices=["cpu", "cuda", "both"], default="both")
    parser.add_argument(
        "--remote-python",
        default=sys.executable,
        help="absolute PyTorch-enabled SSH interpreter with the same installed LabKit",
    )
    args = parser.parse_args()
    exercise(
        args.project.resolve(),
        devices=["cpu", "cuda"] if args.device == "both" else [args.device],
        backends=["local", "ssh"] if args.backend == "all" else [args.backend],
        remote_python=args.remote_python,
    )
