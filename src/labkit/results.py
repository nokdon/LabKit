"""Resolve observed endpoints and their provenance for explicit analyses."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable, Iterator
from pathlib import Path

from . import execution, tracking


def attempt_path(project: Path, run: dict, number: int | None = None) -> Path:
    if not run["attempts"]:
        raise ValueError(f"run {run['id']} has no attempts")
    number = run["attempts"][-1]["number"] if number is None else number
    if type(number) is not int or number not in {a["number"] for a in run["attempts"]}:
        raise ValueError(f"unknown attempt {number} for run {run['id']}")
    return execution._attempt_dir(project, run["id"], number)


def environment(project: Path, run: dict) -> dict | None:
    if not run["attempts"]:
        return None
    successful = run["attempts"][-1]["state"] == "SUCCEEDED"
    return tracking.read_environment(attempt_path(project, run), verified=successful)


def metric_events(project: Path, run: dict) -> Iterator[dict]:
    folder = attempt_path(project, run)
    state = run["attempts"][-1]["state"]
    yield from tracking.read_metrics(
        folder, live=state == "RUNNING", verified=state == "SUCCEEDED"
    )


def compare_runs(project: Path, first: str, second: str) -> dict:
    a, b = [
        execution.inspect_run(project, identifier) for identifier in (first, second)
    ]

    def describe(run: dict) -> dict:
        last = {}
        attempts = run["attempts"]
        if attempts:
            for event in metric_events(project, run):
                for key, value in event["metrics"].items():
                    last[key] = {"step": event["step"], "value": value}
        return {
            "run_id": run["id"],
            "state": run["state"],
            "seed": run["seed"],
            "attempt": attempts[-1]["number"] if attempts else None,
            "attempt_state": attempts[-1]["state"] if attempts else None,
            "latest_observed": last,
        }

    left, right = environment(project, a), environment(project, b)
    return dict(
        left=describe(a),
        right=describe(b),
        configuration_diff=tracking.environment_diff(a["config"], b["config"]),
        environment_available=[left is not None, right is not None],
        environment_diff=tracking.environment_diff(left, right)
        if left is not None and right is not None
        else None,
    )


def execution_profile(env: dict) -> dict:
    """Compare recorded scientific settings, ignoring transient load and device UUID."""
    assigned = env["resources"]
    profile = {
        k: env[k] for k in ("source", "dependencies", "os", "hardware", "python", "git")
    }
    profile["execution_variables"] = {
        k: v
        for k, v in env["execution_variables"].items()
        if k != "CUDA_VISIBLE_DEVICES"
    }
    if "remote_snapshot" in env:
        profile["remote_snapshot"] = env["remote_snapshot"]
    devices = assigned.get("inventory", [])
    profile["gpu_models"] = [d["name"] for d in devices]
    profile["gpu_drivers"] = [d.get("driver_version") for d in devices]
    profile["gpu_capacity_mb"] = [d.get("total_mb") for d in devices]
    profile["cpu_fallback"] = assigned.get("cpu_fallback", False)
    return profile


def _step(value: str | int) -> str | int:
    if value == "last":
        return value
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        return int(value)
    if type(value) is int and value >= 0:
        return value
    raise ValueError("step must be 'last' or a nonnegative integer")


def _settings(run: dict) -> str:
    fields = {k: v for k, v in run["config"].items() if k != "seed"}
    return json.dumps(fields, allow_nan=False, sort_keys=True, separators=(",", ":"))


def _endpoints(
    project: Path, runs: Iterable[dict], metric: str, step: str | int
) -> tuple[list[dict], dict | None]:
    """Collect at most one observation per unique seed from a matched group."""
    observations = []
    seeds = set()
    profile = settings = None
    for run in runs:
        current_settings = _settings(run)
        if settings is not None and settings != current_settings:
            raise ValueError(
                "each analysis group must have identical resolved settings apart from seed"
            )
        settings = current_settings
        seed = run["seed"]
        if seed in seeds:
            raise ValueError(f"duplicate repetition seed in group: {seed}")
        seeds.add(seed)
        obs = {
            "run_id": run["id"],
            "seed": seed,
            "state": run["state"],
            "step": None,
            "value": None,
        }
        if run["state"] == "SUCCEEDED":
            evidence = environment(project, run)
            if evidence is None:
                raise ValueError(f"missing environment evidence for {run['id']}")
            current = execution_profile(evidence)
            if profile is not None and tracking.environment_diff(profile, current):
                raise ValueError(
                    "source, software or hardware differs within parameter group; inspect and compare runs separately"
                )
            profile = current
            for event in metric_events(project, run):
                if metric in event["metrics"] and (
                    step == "last" or event["step"] == step
                ):
                    obs.update(step=event["step"], value=event["metrics"][metric])
        observations.append(obs)
    return observations, profile


def batch_analysis(
    project: Path,
    batch_id: str,
    *,
    metric: str,
    step: str | int,
    methods: list[str],
    missing: str = "error",
    **options,
) -> dict:
    from .statistics import summarize

    from .remote import require_complete_batch

    require_complete_batch(project, batch_id)
    step = _step(step)
    rows = execution.list_runs(project, batch_id)
    if not rows:
        raise ValueError(f"unknown or empty batch {batch_id!r}")
    grouped_runs: dict[str, list[dict]] = {}
    counts = Counter()
    for row in rows:
        run = execution.inspect_run(project, row["id"])
        counts[run["state"]] += 1
        grouped_runs.setdefault(_settings(run), []).append(run)
    groups = []
    for group in grouped_runs.values():
        observations, _ = _endpoints(project, group, metric, step)
        absent = [o["run_id"] for o in observations if o["value"] is None]
        if absent and missing == "error":
            raise ValueError(
                f"missing requested observation for {', '.join(absent)}; inspect states, or explicitly select --missing omit"
            )
        summary = summarize(
            (o["value"] for o in observations),
            methods=methods,
            missing=missing,
            **options,
        )
        groups.append(
            dict(
                parameters=group[0]["config"]["parameters"],
                observations=observations,
                statistics=summary,
            )
        )
    return dict(
        batch_id=batch_id,
        planned=len(rows),
        states=dict(counts),
        metric=metric,
        step=step,
        groups=groups,
    )


def contrast(
    project: Path,
    left_ids: list[str],
    right_ids: list[str],
    *,
    metric: str,
    step: str | int,
    design: str,
    methods: list[str],
    confidence=0.95,
    missing="error",
) -> dict:
    """Compare two explicit sets of repetitions with seed-aware lineage."""
    from .statistics import compare_samples

    if (
        not left_ids
        or not right_ids
        or len(set(left_ids + right_ids)) != len(left_ids + right_ids)
    ):
        raise ValueError("two nonempty disjoint lists of distinct run IDs are required")
    step = _step(step)
    observations = []
    profiles = []
    values = []
    for ids in (left_ids, right_ids):
        runs = (execution.inspect_run(project, identifier) for identifier in ids)
        group, profile = _endpoints(project, runs, metric, step)
        observations.append(group)
        profiles.append(profile)
        values.append({o["seed"]: o["value"] for o in group})
    if all(p is not None for p in profiles) and tracking.environment_diff(*profiles):
        raise ValueError(
            "source or environment differs across selected comparison runs"
        )
    comparison = compare_samples(
        *values, design=design, methods=methods, confidence=confidence, missing=missing
    )
    return dict(
        metric=metric,
        endpoint=step,
        left=observations[0],
        right=observations[1],
        comparison=comparison,
    )
