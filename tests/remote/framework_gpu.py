"""Opt-in real CUDA acceptance over disposable loopback OpenSSH, without a provider."""

import argparse
import json
from pathlib import Path
import shutil
import tempfile
import time

from labkit import config, execution, remote, remote_evidence
from loopback import loopback


def exercise(project, python, framework, gpus):
    project.mkdir(mode=0o700, parents=True, exist_ok=True)
    if any(project.iterdir()):
        raise ValueError("hardware probe requires an empty disposable project")
    source = Path(__file__).resolve().parents[2] / "examples"
    (project / "examples").mkdir()
    shutil.copyfile(
        source / "remote_gpu_probe.py", project / "examples/remote_gpu_probe.py"
    )
    template = config.load(source / "remote_gpu_probe.yaml", project)
    runs = list(template.runs())
    for run in runs:
        run["resources"]["gpus"] = gpus
        run["parameters"]["framework"] = framework
    with tempfile.TemporaryDirectory(prefix="labkit-loop-gpu-") as directory:
        with loopback(Path(directory) / "sshd", python) as server:
            (project / "labkit.profiles.json").write_text(
                json.dumps({"gpu": server.profile})
            )
            batch = remote.prepare(project, runs, backend="ssh", name="gpu", jobs=2)[
                "batch_id"
            ]
            launch = remote.send(project, batch)
            deadline = time.monotonic() + 180
            for run_id in launch["run_ids"]:
                while (job := remote.status(project, run_id))[
                    "remote_state"
                ] not in remote.TERMINAL:
                    if time.monotonic() > deadline:
                        raise TimeoutError("GPU execution exceeded smoke test deadline")
                    time.sleep(0.2)
                if job["remote_state"] != "SUCCEEDED":
                    raise RuntimeError(
                        f"GPU probe failed: {remote.logs(project, run_id, stream='stderr')}"
                    )
                remote.sync(project, run_id)
                remote_evidence.verify_import(project, run_id)
                run = execution.inspect_run(project, run_id)
                folder = execution._attempt_dir(project, run_id, 1)
                rows = json.loads((folder / "artifacts/placements.json").read_bytes())
                assert len(rows) == gpus
                for index, row in enumerate(rows):
                    assert row["driver_pid_match"] and row["value"] == sum(
                        (j + run["seed"] + index) ** 2 for j in range(1, 65)
                    )
                print(
                    json.dumps(
                        {
                            "run": run_id,
                            "snapshot": launch["snapshot"],
                            "seed": run["seed"],
                            "placements": rows,
                            "resources": run["attempts"][0]["resources"],
                        }
                    )
                )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument(
        "--python",
        required=True,
        help="absolute CUDA-enabled remote Python with this LabKit installed",
    )
    parser.add_argument("--framework", choices=["jax", "torch"], required=True)
    parser.add_argument("--gpus", type=int, default=1)
    args = parser.parse_args()
    exercise(args.project.resolve(), args.python, args.framework, args.gpus)
