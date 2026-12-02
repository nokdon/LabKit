"""Read-only NVIDIA inventory and admission policy for a project-local queue."""

from __future__ import annotations

import csv
import os
import subprocess
from collections.abc import Iterable
from typing import Any


class ResourceUnavailable(RuntimeError):
    """The resource request cannot currently be satisfied by this host."""


def discover() -> list[dict]:
    fields = "index,uuid,name,memory.total,memory.free,utilization.gpu,mig.mode.current,driver_version"
    try:
        command = subprocess.run(
            ["nvidia-smi", "--query-gpu=" + fields, "--format=csv,noheader,nounits"],
            text=True,
            capture_output=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ResourceUnavailable(f"NVIDIA discovery failed: {exc}") from exc
    if command.returncode:
        reason = (command.stderr or command.stdout).strip()
        raise ResourceUnavailable(
            f"NVIDIA discovery failed ({command.returncode}): {reason}"
        )
    devices = []
    try:
        for record in csv.reader(command.stdout.splitlines(), skipinitialspace=True):
            index, uuid, name, total, free, utilization, mig, driver = (
                v.strip() for v in record
            )
            if not uuid.startswith("GPU-") or any(d["uuid"] == uuid for d in devices):
                raise ValueError(f"invalid or duplicated GPU UUID {uuid!r}")
            if mig not in {"Enabled", "Disabled", "[N/A]", "N/A"}:
                raise ValueError(f"unknown MIG status: {mig!r}")
            total_mb, free_mb = int(total), int(free)
            percent = None if utilization in {"N/A", "[N/A]"} else int(utilization)
            if not 0 <= free_mb <= total_mb or (
                percent is not None and not 0 <= percent <= 100
            ):
                raise ValueError("invalid device counters")
            devices.append(
                dict(
                    index=int(index),
                    uuid=uuid,
                    name=name,
                    total_mb=total_mb,
                    free_mb=free_mb,
                    utilization=percent,
                    mig=mig,
                    driver_version=driver,
                )
            )
    except (ValueError, csv.Error) as exc:
        raise ResourceUnavailable(f"Unsupported nvidia-smi telemetry: {exc}") from exc
    return devices


def _visible(devices: list[dict]) -> list[dict]:
    """Never expand an inherited device mask; ambiguous ordinals fail closed."""
    mask = os.environ.get("CUDA_VISIBLE_DEVICES")
    if mask is None:
        return devices
    if mask in {"", "-1"}:
        return []
    visible = []
    for token in mask.split(","):
        matches = [dev for dev in devices if dev["uuid"] == token]
        if token.isdecimal() and len(devices) == 1 and token == "0":
            matches = devices
        if len(matches) != 1 or matches[0] in visible:
            raise ResourceUnavailable(
                "Cannot resolve inherited CUDA_VISIBLE_DEVICES unambiguously; use full GPU UUIDs"
            )
        visible.append(matches[0])
    return visible


def allocation(
    request: dict,
    inventory: list[dict],
    active: Iterable[dict],
    discovery_error: str | None = None,
) -> dict | None:
    """Return a reservation, None for queue contention, or an actionable error."""
    count = request["gpus"]
    memory = request["gpu_memory_mb"]
    limit = request["slots_per_gpu"]

    def result(chosen: list[dict], reason: str | None = None) -> dict[str, Any]:
        uuids = [d["uuid"] for d in chosen]
        return dict(
            gpus=len(uuids),
            devices=uuids,
            cpu_fallback=bool(reason),
            reason=reason,
            gpu_memory_mb=memory if uuids else 0,
            slots_per_gpu=limit,
            inventory=chosen,
            environment={"CUDA_VISIBLE_DEVICES": ",".join(uuids)},
        )

    if not count:
        return result([])
    try:
        if discovery_error:
            raise ResourceUnavailable(discovery_error)
        supported = [
            d
            for d in _visible(inventory)
            if d["mig"] != "Enabled" and d["total_mb"] >= memory
        ]
        if len(supported) < count:
            raise ResourceUnavailable(
                f"Requested {count} full GPU(s) with {memory} MiB each; "
                f"{len(supported)} eligible device(s)"
            )
        reservations = list(active)
        chosen = []
        temporarily_blocked = 0
        for device in supported:
            users = [r for r in reservations if device["uuid"] in r["devices"]]
            capacity = min([limit] + [r["slots_per_gpu"] for r in users])
            reserved_mb = sum(r["gpu_memory_mb"] for r in users)
            if len(users) < capacity and memory <= max(
                0, device["free_mb"] - reserved_mb
            ):
                chosen.append(device)
            elif users:
                temporarily_blocked += 1
        if len(chosen) >= count:
            return result(chosen[:count])
        if len(chosen) + temporarily_blocked >= count:
            return None
        raise ResourceUnavailable(
            f"Insufficient free GPU memory for {count} x {memory} MiB"
        )
    except ResourceUnavailable as exc:
        if request["allow_cpu_fallback"]:
            return result([], str(exc))
        raise
