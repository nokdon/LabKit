"""Exercise the selected numerical framework through the same CPU experiment SDK."""

import importlib.metadata
import json
import os
import random
import sys

from labkit import Experiment


def calculate(framework, values):
    details = {}
    if framework == "numpy":
        import numpy as np

        x = np.asarray(values, dtype=np.float64)
        answer = float(np.dot(x, x))
        device = "cpu"
    elif framework == "scipy":
        from scipy.linalg.blas import ddot

        answer = float(ddot(values, values))
        device = "cpu"
    elif framework == "jax":
        import jax
        import jax.numpy as jnp

        x = jnp.asarray(values, dtype=jnp.int32)
        result = jax.jit(jnp.vdot)(x, x)
        answer = float(result.block_until_ready())
        (device,) = {d.platform for d in result.devices()}
        details["jaxlib"] = importlib.metadata.version("jaxlib")
    elif framework == "torch":
        import torch

        x = torch.tensor(values, dtype=torch.float64, device="cpu")
        result = torch.dot(x, x)
        answer = result.item()
        device = result.device.type
        details["cuda_build"] = torch.version.cuda
    else:
        raise ValueError(f"unknown framework {framework!r}")
    return answer, device, details


with Experiment.from_environment() as exp:
    backend = exp.config["framework"]
    values = random.Random(exp.seed).sample(range(1, 32), 6)
    result, device, details = calculate(backend, values)
    expected = sum(x * x for x in values)
    if result != expected or device != "cpu":
        raise RuntimeError(
            f"expected CPU result {expected}, observed {result} on {device}"
        )
    if exp.resources["gpus"] != 0 or os.environ.get("CUDA_VISIBLE_DEVICES") != "":
        raise RuntimeError("CPU assignment must export an empty CUDA device mask")
    if sys.stdin.buffer.read(1) != b"":
        raise RuntimeError("expected noninteractive stdin at EOF")
    evidence = {
        "framework": backend,
        "version": importlib.metadata.version(backend),
        "python": sys.version.split()[0],
        "device": device,
        "seed": exp.seed,
        "input": values,
        "dot": result,
        "CUDA_VISIBLE_DEVICES": "",
        "stdin": "EOF",
        **details,
    }
    exp.log(step=0, metrics={"dot": result})
    exp.set_metadata(evidence)
    print(json.dumps(evidence, sort_keys=True))
