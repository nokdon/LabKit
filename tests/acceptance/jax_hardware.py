"""Opt-in local hardware audit. Run with a CUDA-capable JAX and installed LabKit."""

import argparse
import csv
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def measure():
    import jax
    import jax.numpy as jnp
    from labkit import Experiment

    with Experiment.from_environment() as exp:
        target = exp.config["platform"]
        devices = jax.local_devices()
        assert devices and jax.default_backend() == target, devices
        device = devices[0]
        mask = os.environ["CUDA_VISIBLE_DEVICES"]
        assert mask == ",".join(exp.resources["devices"])
        assert exp.resources["cpu_fallback"] is False
        if target == "gpu":
            assert len(devices) == exp.resources["gpus"] == 1
        else:
            assert mask == "" and exp.resources["gpus"] == 0
        n = 257
        x = jax.device_put(jnp.float64(exp.seed), device)
        permutation = jax.random.permutation(jax.random.key(exp.seed), jnp.arange(n))
        order = jax.device_get(permutation)
        assert sorted(order.tolist()) == list(range(n))
        k = jax.device_put(permutation.astype(jnp.float64), device)
        compute = jax.jit(jax.value_and_grad(lambda t, a: jnp.sum((a + t) ** 2)))
        executable = compute.lower(x, k).compile()
        energy, derivative = jax.block_until_ready(executable(x, k))
        assert energy.device == derivative.device == device
        assert energy.dtype == derivative.dtype == jnp.float64
        linear = n * (n - 1) // 2
        expected = (
            n * (n - 1) * (2 * n - 1) // 6 + 2 * exp.seed * linear + n * exp.seed**2
        )
        assert float(energy) == expected
        assert float(derivative) == 2 * (linear + n * exp.seed)
        if target == "gpu":
            inventory = subprocess.check_output(
                [
                    "nvidia-smi",
                    f"--id={mask}",
                    "--query-compute-apps=gpu_uuid,pid",
                    "--format=csv,noheader,nounits",
                ],
                text=True,
            )
            pids = {
                (uuid.strip(), int(pid))
                for uuid, pid in csv.reader(inventory.splitlines())
            }
            assert (mask, os.getpid()) in pids, (
                "NVIDIA driver did not associate this process with its assigned GPU"
            )
        exp.log(
            step=0, metrics={"energy": float(energy), "derivative": float(derivative)}
        )
        exp.set_metadata(
            {
                "backend": device.platform,
                "device": device.device_kind,
                "dtype": str(energy.dtype),
                "driver_pid_match": target == "gpu",
                "seed": exp.seed,
                "permutation_sha256": hashlib.sha256(order.tobytes()).hexdigest(),
            }
        )


def audit(project):
    project.mkdir(parents=True, exist_ok=True)
    if any(project.iterdir()):
        raise ValueError("the hardware audit requires an empty disposable directory")
    shutil.copyfile(__file__, project / "probe.py")

    def cli(*args):
        process = subprocess.run(
            [sys.executable, "-m", "labkit", *args],
            cwd=project,
            capture_output=True,
            text=True,
            timeout=300,
        )
        if process.returncode:
            raise RuntimeError(
                f"{args} returned {process.returncode}\n{process.stderr}\n{process.stdout}"
            )
        return json.loads(process.stdout)

    observations = []
    for target, seeds in (("gpu", [17, 31]), ("cpu", [17])):
        env = {"JAX_ENABLE_X64": "true", "XLA_PYTHON_CLIENT_PREALLOCATE": "false"}
        if target == "gpu":
            env["JAX_PLATFORMS"] = "cuda"
        spec = dict(
            name=f"jax_{target}",
            entrypoint="probe.py",
            parameters={"platform": target},
            env=env,
            seeds=seeds,
            resources={
                "gpus": int(target == "gpu"),
                "allow_cpu_fallback": False,
                "gpu_memory_mb": 256 if target == "gpu" else 0,
            },
            metrics=["energy", "derivative"],
        )
        (project / "probe.yaml").write_text(json.dumps(spec))
        original = cli("run", "probe.yaml")["runs"]
        ids = [row["id"] for row in original]
        if target == "gpu":
            comparison = cli("reproduce", ids[0])
            assert comparison["configuration_diff"] == {}
            assert (
                comparison["left"]["latest_observed"]
                == comparison["right"]["latest_observed"]
            )
            child_id = comparison["right"]["run_id"]
            assert (
                child_id not in ids and cli("inspect", child_id)["parent_run"] == ids[0]
            )
            ids.append(child_id)
        for run in ids:
            assert cli("verify", run)["verified"]
            attempt = project / ".labkit" / "runs" / run / "attempts/1"
            observations.append(
                dict(
                    run=run,
                    evidence=json.loads((attempt / "metadata.json").read_text()),
                    metrics=json.loads((attempt / "metrics.jsonl").read_text())[
                        "metrics"
                    ],
                )
            )
    first, second, replay = (entry["evidence"] for entry in observations[:3])
    assert first["permutation_sha256"] != second["permutation_sha256"]
    assert first == replay
    versions = {}
    for package in importlib.metadata.distributions():
        name = package.metadata["Name"].lower().replace("_", "-")
        if name in {"jax", "jaxlib"} or name.startswith(
            ("jax-cuda", "nvidia-cuda-runtime", "nvidia-cudnn")
        ):
            versions[name] = package.version
    print(json.dumps({"versions": versions, "observations": observations}, indent=2))


if __name__ == "__main__":
    if "LABKIT_RUN_ID" in os.environ:
        measure()
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument(
            "--project", type=Path, help="empty directory for retaining run evidence"
        )
        args = parser.parse_args()
        if args.project:
            audit(args.project.resolve())
        else:
            with tempfile.TemporaryDirectory(prefix="labkit-jax-audit-") as directory:
                audit(Path(directory))
