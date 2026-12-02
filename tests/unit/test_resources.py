import subprocess

import pytest

from labkit.config import RESOURCE_DEFAULTS
from labkit.resources import ResourceUnavailable, allocation, discover


def gpu(index, memory=8192, free=7500, **extra):
    return {
        "index": index,
        "uuid": f"GPU-{index}",
        "total_mb": memory,
        "free_mb": free,
        "mig": "Disabled",
        **extra,
    }


def test_mixed_slots_memory_and_multi_gpu(monkeypatch):
    monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)
    request = {
        **RESOURCE_DEFAULTS,
        "gpus": 1,
        "gpu_memory_mb": 1500,
        "slots_per_gpu": 2,
    }
    devices = [gpu(0), gpu(1)]
    first = allocation(request, devices, [])
    assert first["devices"] == ["GPU-0"]
    assert allocation(request, devices, [first])["devices"] == ["GPU-0"]
    assert allocation({**request, "slots_per_gpu": 1}, devices, [first])["devices"] == [
        "GPU-1"
    ]
    assert allocation({**request, "gpus": 2}, devices, [first])["devices"] == [
        "GPU-0",
        "GPU-1",
    ]
    assert allocation({**request, "gpus": 2}, devices, [first, first]) is None


def test_visibility_masks_and_cpu_fallback(monkeypatch):
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "GPU-1")
    req = {**RESOURCE_DEFAULTS, "gpus": 1}
    assert allocation(req, [gpu(0), gpu(1)], [])["devices"] == ["GPU-1"]
    with pytest.raises(ResourceUnavailable, match="eligible"):
        allocation({**req, "gpus": 2}, [gpu(0), gpu(1)], [])
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0")
    with pytest.raises(ResourceUnavailable, match="UUID"):
        allocation(req, [gpu(0), gpu(1)], [])
    fallback = allocation({**req, "allow_cpu_fallback": True}, [], [], "driver missing")
    assert fallback["cpu_fallback"] and fallback["reason"] == "driver missing"
    assert fallback["environment"]["CUDA_VISIBLE_DEVICES"] == ""
    assert allocation(RESOURCE_DEFAULTS, [], [])["devices"] == []


def test_admission_reports_external_memory_and_mig(monkeypatch):
    monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)
    req = {**RESOURCE_DEFAULTS, "gpus": 1, "gpu_memory_mb": 512}
    with pytest.raises(ResourceUnavailable, match="free GPU memory"):
        allocation(req, [gpu(0, free=400)], [])
    with pytest.raises(ResourceUnavailable, match="eligible"):
        allocation(req, [gpu(0, mig="Enabled")], [])


def test_driver_csv_and_unsupported_telemetry(monkeypatch):
    typ = type(
        "Result",
        (),
        {"returncode": 0, "stdout": "0, GPU-A, Card X, 1000, 301, 55, [N/A], 550.1\n"},
    )
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: typ)
    assert discover() == [
        {
            "index": 0,
            "uuid": "GPU-A",
            "name": "Card X",
            "total_mb": 1000,
            "free_mb": 301,
            "utilization": 55,
            "mig": "[N/A]",
            "driver_version": "550.1",
        }
    ]
    typ.stdout = "0, GPU-A, X, [N/A], 301, 55, [N/A], 550.1\n"
    with pytest.raises(ResourceUnavailable, match="Unsupported"):
        discover()
