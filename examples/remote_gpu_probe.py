"""Small CUDA placement check for one or more allocated GPUs, with an integer oracle."""

import csv
import json
import os
import subprocess

from labkit import Experiment


def compute(framework, index, shift):
    if framework == "jax":
        import jax
        import jax.numpy as jnp

        devices = jax.local_devices()
        assert jax.default_backend() == "gpu" and jax.config.x64_enabled
        device = devices[index]
        with jax.default_device(device):
            values = jnp.arange(1, 65, dtype=jnp.float64) + shift
            result = jax.jit(lambda x: jnp.sum(x**2))(values).block_until_ready()
        assert result.device == device and device.platform == "gpu"
        assert result.dtype == jnp.float64
        return float(result), len(devices), device.device_kind, jax.__version__
    if framework == "torch":
        import torch

        assert torch.cuda.is_available()
        device = torch.device("cuda", index)
        values = torch.arange(1, 65, dtype=torch.float64, device=device) + shift
        result = values.square().sum()
        torch.cuda.synchronize(device)
        assert result.device == device and result.dtype == torch.float64
        return (
            result.item(),
            torch.cuda.device_count(),
            torch.cuda.get_device_name(device),
            torch.__version__,
        )
    raise ValueError("the GPU probe accepts jax or torch")


with Experiment.from_environment() as exp:
    uuids = exp.resources["devices"]
    assert (
        uuids
        and not exp.resources["cpu_fallback"]
        and exp.resources["gpus"] == len(uuids)
    )
    assert os.environ["CUDA_VISIBLE_DEVICES"] == ",".join(uuids)
    observations = []
    for index, uuid in enumerate(uuids):
        shift = exp.seed + index
        value, count, model, version = compute(exp.config["framework"], index, shift)
        assert count == len(uuids)
        expected = 64 * 65 * 129 // 6 + shift * 64 * 65 + 64 * shift**2
        assert value == expected
        processes = subprocess.check_output(
            [
                "nvidia-smi",
                "--id=" + uuid,
                "--query-compute-apps=gpu_uuid,pid",
                "--format=csv,noheader,nounits",
            ],
            text=True,
        )
        assert (uuid, str(os.getpid())) in {
            tuple(field.strip() for field in row)
            for row in csv.reader(processes.splitlines())
        }
        observations.append(
            {
                "index": index,
                "uuid": uuid,
                "model": model,
                "value": value,
                "pid": os.getpid(),
                "driver_pid_match": True,
                "framework": exp.config["framework"],
                "version": version,
            }
        )
        exp.log(step=index, metrics={"sum_squares": value})
    exp.save_artifact("placements.json", json.dumps(observations))
