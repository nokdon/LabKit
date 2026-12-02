"""Opt-in local CUDA allocator failure and explicit checkpoint restoration smoke test."""

import argparse
import json
from pathlib import Path

from labkit import config, execution, tracking


WORKLOAD = """import torch
from labkit import Experiment
with Experiment.from_environment() as e:
    assert torch.cuda.is_available() and torch.cuda.device_count() == 1
    assert not e.resources['cpu_fallback']
    if e.resume_path is None:
        e.save_checkpoint('seed.txt', str(e.seed))
        total = torch.cuda.get_device_properties(0).total_memory
        torch.cuda.set_per_process_memory_fraction((8 * 1024**2) / total, 0)
        # Exceed the process-local 8 MiB CUDA allocator cap without filling the GPU.
        torch.empty(32 * 1024**2, dtype=torch.uint8, device='cuda:0')
        raise AssertionError('CUDA allocator failed to enforce its limit')
    saved = int(e.resume_path.read_text())
    assert saved == e.seed
    observed = torch.tensor(saved, device='cuda:0').square()
    assert observed.is_cuda and observed.item() == saved * saved
    e.log(metrics={'square': observed.item()}, step=0)
"""


def exercise(project: Path) -> None:
    project.mkdir(mode=0o700, parents=True, exist_ok=True)
    if any(project.iterdir()):
        raise ValueError("use an empty disposable project")
    (project / "probe.py").write_text(WORKLOAD)
    design = config.plan(
        {
            "name": "cuda_allocator",
            "entrypoint": "probe.py",
            "source_files": ["probe.py"],
            "seeds": [13],
            "resources": {"gpus": 1, "allow_cpu_fallback": False},
            "checkpoints": ["seed.txt"],
            "metrics": ["square"],
        },
        project,
    )
    batch = execution.submit(project, design.runs())
    execution.drain(project, batch_id=batch)
    rid = execution.list_runs(project, batch)[0]["id"]
    first = execution.inspect_run(project, rid)
    assert first["state"] == "FAILED", first
    folder = execution._attempt_dir(project, rid, 1)
    stderr = (folder / "stderr.log").read_text()
    assert "OutOfMemoryError" in stderr, stderr
    execution.retry(project, rid, resume="seed.txt")
    execution.drain(project, run_id=rid)
    final = execution.inspect_run(project, rid)
    attempts = final["attempts"]
    assert [a["state"] for a in attempts] == ["FAILED", "SUCCEEDED"], final
    assert json.loads(attempts[1]["resume"]) == [1, "seed.txt"]
    folder = execution._attempt_dir(project, rid, 2)
    tracking.verify_outputs(folder, final["config"])
    assert (
        list(tracking.read_metrics(folder, verified=True))[0]["metrics"]["square"]
        == 169
    )
    print(
        json.dumps(
            {
                "run": rid,
                "square": 169,
                "states": ["FAILED", "SUCCEEDED"],
                "devices": [a["resources"]["devices"] for a in attempts],
            }
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, required=True)
    exercise(parser.parse_args().project.resolve())
