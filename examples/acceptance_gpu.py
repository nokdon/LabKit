"""Small exact PyTorch calculation for checking execution and evidence across backends."""

import csv
import json
import os
import subprocess

import torch

from labkit import Experiment


def physical_uuid(device, assigned):
    reported = getattr(torch.cuda.get_device_properties(device), "uuid", None)
    if reported is not None:
        if str(reported).lower().removeprefix("gpu-") != assigned.lower().removeprefix(
            "gpu-"
        ):
            raise RuntimeError("PyTorch device UUID differs from LabKit's assignment")
        return assigned, "torch.cuda.get_device_properties"
    raw = subprocess.check_output(
        [
            "nvidia-smi",
            "--id=" + assigned,
            "--query-compute-apps=gpu_uuid,pid",
            "--format=csv,noheader,nounits",
        ],
        text=True,
    )
    if (assigned, str(os.getpid())) not in {
        tuple(field.strip() for field in row) for row in csv.reader(raw.splitlines())
    }:
        raise RuntimeError("NVIDIA could not confirm this process on the assigned GPU")
    return assigned, "nvidia-smi process inventory"


with Experiment.from_environment() as exp:
    uuids = exp.resources["devices"]
    if exp.resources["cpu_fallback"] or len(uuids) > 1:
        raise ValueError(
            "the acceptance study requires explicitly requested CPU or one GPU"
        )
    device = torch.device("cuda:0" if uuids else "cpu")
    if os.environ.get("CUDA_VISIBLE_DEVICES") != ",".join(uuids):
        raise RuntimeError("unexpected device visibility")
    n = exp.config["terms"]
    if type(n) is not int or n != 16:
        raise ValueError("the acceptance study requires exactly 16 terms")
    expected = sum((k + exp.seed) ** 2 for k in range(1, n + 1))
    if expected > torch.iinfo(torch.int64).max:
        raise OverflowError("the exact sum of squares exceeds the torch.int64 range")
    values = torch.arange(1, n + 1, dtype=torch.int64, device=device) + exp.seed
    total = values.square().sum()
    if values.device != device or total.device != device or total.dtype != torch.int64:
        raise RuntimeError("unexpected tensor device or dtype")
    result = int(total.item())
    if result != expected:
        raise ArithmeticError("the tensor result differs from the exact integer sum")
    uuid, evidence = physical_uuid(device, uuids[0]) if uuids else (None, "CPU tensor")
    record = {
        "run_id": exp.run_id,
        "seed": exp.seed,
        "terms": n,
        "result": result,
        "framework": "PyTorch",
        "framework_version": str(torch.__version__),
        "device": str(total.device),
        "dtype": str(total.dtype),
        "gpu_uuid": uuid,
        "placement_evidence": evidence,
    }
    exp.log(step=n, metrics={"seed": exp.seed, "sum_squares": result})
    exp.set_metadata(record)
    exp.save_artifact("result.json", json.dumps(record))
    exp.save_checkpoint(
        "state.json",
        json.dumps(
            {
                "run_id": exp.run_id,
                "seed": exp.seed,
                "completed_terms": n,
                "sum_squares": result,
            }
        ),
    )
    print(json.dumps(record), flush=True)
