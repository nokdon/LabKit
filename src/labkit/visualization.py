"""Publication figures from verified run observations with portable provenance."""

from __future__ import annotations

import hashlib
import json
import math
import os
import tempfile
from collections import Counter
from pathlib import Path

from . import execution, results, tracking
from .statistics import summarize

CURVES = {"line", "scatter", "convergence", "band"}
DISTRIBUTIONS = {"ecdf", "histogram", "box", "violin"}
KINDS = sorted(CURVES | DISTRIBUTIONS | {"sensitivity", "heatmap"})
PALETTE = ("#0072B2", "#D55E00", "#009E73", "#CC79A7", "#E69F00", "#56B4E9", "#222222")


def _json(value) -> str:
    return json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":"))


def _digest(value) -> str:
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _endpoint(step: str | int) -> str | int:
    if step == "last":
        return step
    if isinstance(step, str) and step.isdecimal():
        step = int(step)
    if type(step) is not int or step < 0:
        raise ValueError("step must be 'last' or a nonnegative integer")
    return step


def _observations(project, run_ids, metric, step, trajectory):
    rows = []
    for identifier in run_ids:
        run = execution.inspect_run(project, identifier)
        if run["state"] != "SUCCEEDED":
            raise ValueError(
                f"selected run {identifier} is {run['state']}; plots require successful runs"
            )
        folder = results.attempt_path(project, run)
        env = tracking.read_environment(folder, verified=True)
        points = []
        for event in results.metric_events(project, run):
            if metric in event["metrics"] and (
                trajectory or step == "last" or step == event["step"]
            ):
                point = [event["step"], event["metrics"][metric]]
                coordinates = point if trajectory else point[1:]
                for value in coordinates:
                    if type(value) is int and value != float(value):
                        raise ValueError(
                            "plot coordinate has no exact binary64 representation; use an explicit origin or scale"
                        )
                if trajectory:
                    points.append(point)
                else:
                    points = [point]
        if not points:
            raise ValueError(
                f"run {identifier} has no requested observation of {metric!r} at {step}"
            )
        rows.append(
            {
                "run_id": identifier,
                "batch_id": run["batch_id"],
                "attempt": run["attempts"][-1]["number"],
                "config": run["config"],
                "seed": run["seed"],
                "config_sha256": run["digest"],
                "profile_sha256": _digest(results.execution_profile(env)),
                "points": points,
            }
        )
    return rows


def _group(rows, vary=()):
    groups = {}
    for row in rows:
        fixed = {k: v for k, v in row["config"].items() if k != "seed"}
        params = dict(fixed["parameters"])
        for name in vary:
            if name not in params:
                raise ValueError(
                    f"run {row['run_id']} lacks selected parameter {name!r}"
                )
            params.pop(name)
        fixed["parameters"] = params
        signature = (row["batch_id"], _json(fixed), row["profile_sha256"])
        groups.setdefault(signature, []).append(row)
    if vary and len(groups) != 1:
        raise ValueError(
            "factor plots require one batch, one execution profile and identical fixed settings"
        )
    for group in groups.values():
        seen = set()
        for row in group:
            case = (
                row["seed"],
                *(_json(row["config"]["parameters"][key]) for key in vary),
            )
            if case in seen:
                raise ValueError(
                    f"duplicate repetition in figure group for seed {row['seed']}"
                )
            seen.add(case)
    return list(groups.values())


def _group_labels(groups, *, trajectories=False):
    definitions = [g[0]["config"]["parameters"] for g in groups]
    keys = sorted({key for params in definitions for key in params})
    varies = [
        key
        for key in keys
        if len({_json(p[key]) if key in p else "<absent>" for p in definitions}) > 1
    ]
    labels = [
        ", ".join(
            f"{key}={_json(p[key]) if key in p else '<absent>'}" for key in varies
        )
        or group[0]["config"]["name"]
        for group, p in zip(groups, definitions)
    ]
    if trajectories:
        labels = [
            f"{label}, seed {group[0]['seed']}" for label, group in zip(labels, groups)
        ]
    # Distinct submissions or execution profiles may have the same parameter settings.
    for field in ("batch_id", "profile_sha256"):
        duplicated = {label for label, n in Counter(labels).items() if n > 1}
        if duplicated:
            tag = "batch" if field == "batch_id" else "profile"
            labels = [
                f"{label} · {tag} {group[0][field][:8]}"
                if label in duplicated
                else label
                for label, group in zip(labels, groups)
            ]
    duplicated = {label for label, n in Counter(labels).items() if n > 1}
    return [
        f"{label} · {group[0]['run_id'][:8]}" if label in duplicated else label
        for label, group in zip(labels, groups)
    ]


def _positive(values, scale, label):
    if scale == "log" and any(v <= 0 for v in values):
        raise ValueError(f"{label} log axis requires strictly positive coordinates")


def _curves(ax, rows, opt):
    if opt["kind"] == "band":
        groups = _group(rows)
    else:
        groups = [[row] for row in rows]
    derived = []
    group_labels = _group_labels(groups, trajectories=opt["kind"] != "band")
    for i, group in enumerate(groups):
        first = group[0]
        color = PALETTE[i % len(PALETTE)]
        x, y = zip(*first["points"])
        _positive(x, opt["xscale"], "step")
        label = group_labels[i]
        if opt["kind"] == "band":
            if len(group) < 2:
                raise ValueError(
                    "a pointwise band requires at least two independent seeds per group"
                )
            if any([p[0] for p in row["points"]] != list(x) for row in group):
                raise ValueError(
                    "pointwise bands require identical recorded step grids across seeds"
                )
            method = opt["interval"]
            means, low, high = [], [], []
            seeds = [row["seed"] for row in group]
            for column in zip(*(row["points"] for row in group)):
                summary = summarize(
                    (p[1] for p in column),
                    methods=["mean", method],
                    confidence=opt["confidence"],
                    bootstrap_seed=opt["bootstrap_seed"],
                    n_resamples=opt["n_resamples"],
                )
                lo, hi = summary["results"][method]
                means.append(summary["results"]["mean"])
                low.append(lo)
                high.append(hi)
            _positive(low + high + means, opt["yscale"], "band")
            ax.fill_between(x, low, high, color=color, alpha=0.2)
            label = f"{group_labels[i]} mean (n={len(group)})"
            ax.plot(x, means, marker=".", color=color, label=label)
            derived.append(
                {
                    "group": i + 1,
                    "label": label,
                    "runs": [r["run_id"] for r in group],
                    "seeds": seeds,
                    "steps": x,
                    "mean": means,
                    "lower": low,
                    "upper": high,
                }
            )
        elif opt["kind"] == "scatter":
            _positive(y, opt["yscale"], "metric")
            ax.scatter(x, y, color=color, s=18, label=label)
        else:
            _positive(y, opt["yscale"], "metric")
            ax.plot(x, y, color=color, marker=".", linewidth=1.5, label=label)
        if opt["kind"] != "band":
            derived.append({"label": label, "runs": [first["run_id"]]})
    ax.legend()
    return "Recorded step", opt["metric"], derived


def _distributions(ax, rows, opt):
    import numpy as np

    groups = _group(rows)
    samples = [[r["points"][0][1] for r in group] for group in groups]
    labels = [
        f"{label} (n={len(g)})" for label, g in zip(_group_labels(groups), groups)
    ]
    derived = [
        {"group": i + 1, "label": labels[i], "runs": [r["run_id"] for r in group]}
        for i, group in enumerate(groups)
    ]
    flat = [v for values in samples for v in values]
    kind = opt["kind"]
    if kind in {"box", "violin"}:
        if opt["xscale"] != "linear":
            raise ValueError("group categories require a linear x axis")
        _positive(flat, opt["yscale"], "metric")
        if kind == "box":
            # 1.5-IQR whiskers; keep and display all outside points.
            ax.boxplot(samples, showfliers=True, whis=1.5)
        else:
            if any(len(set(g)) < 2 for g in samples):
                raise ValueError(
                    "violins require at least two distinct values per group"
                )
            ax.violinplot(samples, showextrema=True, bw_method="scott")
        ax.set_xticks(range(1, len(groups) + 1), labels)
        return "Configuration group", opt["metric"], derived
    _positive(flat, opt["xscale"], "metric")
    if opt["yscale"] != "linear":
        raise ValueError(
            "histogram counts and empirical probabilities include zero; use a linear y axis"
        )
    if kind == "histogram":
        edges = np.histogram_bin_edges(flat, bins=opt["bins"])
        _positive(edges, opt["xscale"], "histogram edges")
        for i, values in enumerate(samples):
            counts, _ = np.histogram(values, bins=edges)
            ax.stairs(counts, edges, label=labels[i], color=PALETTE[i % len(PALETTE)])
            derived[i].update(edges=edges.tolist(), counts=counts.tolist())
        ylabel = "Count"
    else:
        for i, values in enumerate(samples):
            x = sorted(values)
            y = [j / len(x) for j in range(len(x) + 1)]
            ax.step(
                [x[0], *x],
                y,
                where="post",
                label=labels[i],
                color=PALETTE[i % len(PALETTE)],
            )
        ylabel = "Empirical cumulative probability"
        ax.set_ylim(0, 1.02)
    ax.legend()
    return opt["metric"], ylabel, derived


def _factors(ax, rows, opt):
    fields = [opt["parameter"]]
    if opt["kind"] == "heatmap":
        fields.append(opt["parameter_y"])
    if any(not isinstance(s, str) or not s for s in fields) or len(set(fields)) != len(
        fields
    ):
        raise ValueError("select distinct parameter names for each factor axis")
    _group(rows, vary=fields)
    cells = {}
    level_types = [{} for _ in fields]
    for row in rows:
        coordinates = tuple(row["config"]["parameters"][key] for key in fields)
        if any(
            type(x) not in (int, float) or not math.isfinite(x) for x in coordinates
        ):
            raise ValueError("factor plots require finite numeric parameter levels")
        for level, known in zip(coordinates, level_types):
            encoded = _json(level)
            if known.setdefault(float(level), encoded) != encoded:
                raise ValueError(
                    "distinct parameter values map to the same numeric plot coordinate"
                )
        cells.setdefault(coordinates, []).append(row)
    x = sorted({point[0] for point in cells})
    derived = []
    values = {}
    for point, group in sorted(cells.items()):
        avg = summarize((r["points"][0][1] for r in group), methods=["mean"])[
            "results"
        ]["mean"]
        values[point] = avg
        derived.append(
            {
                "levels": point,
                "runs": [r["run_id"] for r in group],
                "n": len(group),
                "mean": avg,
            }
        )
    if len(fields) == 1:
        y = [values[t,] for t in x]
        _positive(x, opt["xscale"], "parameter")
        _positive(y, opt["yscale"], "mean")
        ax.plot(x, y, color=PALETTE[0], marker="o")
        return fields[0], f"Mean {opt['metric']}", derived
    if opt["xscale"] != "linear" or opt["yscale"] != "linear":
        raise ValueError(
            "heatmap cells use categorical parameter levels and require linear axes"
        )
    y = sorted({point[1] for point in cells})
    if len(cells) != len(x) * len(y):
        raise ValueError(
            "heatmap requires a complete grid of selected parameter levels"
        )
    z = [[values[xi, yi] for xi in x] for yi in y]
    surface = ax.imshow(
        z, aspect="auto", interpolation="nearest", origin="lower", cmap="viridis"
    )
    ax.set_xticks(range(len(x)), [str(t) for t in x])
    ax.set_yticks(range(len(y)), [str(t) for t in y])
    ax.figure.colorbar(surface, ax=ax, label=f"Mean {opt['metric']}")
    return fields[0], fields[1], derived


def _save(figure, output, manifest, fmt):
    """Prepare both files; link the sidecar before publishing the figure."""
    sidecar = output.with_name(output.name + ".json")
    description = f"LabKit run IDs and analysis in {sidecar.name}"
    metadata = {"Subject" if fmt == "pdf" else "Description": description}
    with tempfile.TemporaryDirectory(
        dir=output.parent, prefix=".labkit-figure-"
    ) as work:
        image = Path(work) / "figure"
        info = Path(work) / "manifest"
        with image.open("xb") as stream:
            figure.savefig(
                stream, format=fmt, dpi=manifest["analysis"]["dpi"], metadata=metadata
            )
            stream.flush()
            os.fsync(stream.fileno())
        with image.open("rb") as stream:
            manifest["image_sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
        with info.open("xb") as stream:
            stream.write(
                json.dumps(manifest, indent=2, allow_nan=False).encode() + b"\n"
            )
            stream.flush()
            os.fsync(stream.fileno())
        os.link(info, sidecar)
        try:
            os.link(image, output)
        except OSError:
            if sidecar.exists() and sidecar.samefile(info):
                sidecar.unlink()
            raise
        fd = os.open(output.parent, os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    return {
        "figure": str(output),
        "manifest": str(sidecar),
        "sha256": manifest["image_sha256"],
        "runs": [row["run_id"] for row in manifest["runs"]],
    }


def plot_runs(
    project: Path,
    run_ids,
    *,
    metric: str,
    kind: str,
    output: Path,
    step="last",
    xlabel=None,
    ylabel=None,
    title=None,
    font_family="DejaVu Sans",
    font_size=10,
    width=7,
    height=4.5,
    dpi=150,
    xscale="linear",
    yscale="linear",
    bins=10,
    parameter=None,
    parameter_y=None,
    aggregate=None,
    interval=None,
    confidence=0.95,
    bootstrap_seed=None,
    n_resamples=9999,
) -> dict:
    """Export a new PNG, SVG or PDF plus a verified-input JSON manifest."""
    if isinstance(run_ids, str):
        raise ValueError("pass a sequence of run IDs")
    ids = list(run_ids)
    if not ids or len(ids) != len(set(ids)):
        raise ValueError("select one or more distinct run IDs")
    if kind not in KINDS or not isinstance(metric, str) or not metric:
        raise ValueError(f"select a metric and plot kind from {', '.join(KINDS)}")
    output = Path(output)
    fmt = output.suffix.lower().lstrip(".")
    if fmt not in ("png", "svg", "pdf"):
        raise ValueError("figure filename must end in .png, .svg or .pdf")
    if (
        output.exists()
        or output.is_symlink()
        or output.with_name(output.name + ".json").exists()
    ):
        raise FileExistsError(f"figure or manifest already exists for {output}")
    if not output.parent.is_dir():
        raise ValueError(f"figure output directory does not exist: {output.parent}")
    storage = Path(project).resolve() / ".labkit"
    destination = output.parent.resolve()
    if destination.is_relative_to(storage) and not destination.is_relative_to(
        storage / "reports"
    ):
        raise ValueError(
            "choose a figure destination outside tracking storage or inside .labkit/reports"
        )
    step = _endpoint(step)
    if kind in CURVES and step != "last":
        raise ValueError(
            "trajectory plots use all recorded steps; omit the endpoint step"
        )
    if kind == "band" and interval not in ("t_ci", "bootstrap_ci"):
        raise ValueError("select a pointwise band interval: t_ci or bootstrap_ci")
    if kind != "band" and interval is not None:
        raise ValueError("interval applies only to band plots")
    if kind in ("heatmap", "sensitivity") and aggregate != "mean":
        raise ValueError("factor plots require explicit aggregate='mean'")
    if kind not in ("heatmap", "sensitivity") and (
        aggregate is not None or parameter is not None
    ):
        raise ValueError("parameter and aggregate apply only to factor plots")
    if kind != "heatmap" and parameter_y is not None:
        raise ValueError("parameter_y applies only to heatmaps")
    if xscale not in ("linear", "log") or yscale not in ("linear", "log"):
        raise ValueError("axis scales must be linear or log")
    if type(bins) is not int or not 1 <= bins <= 10000:
        raise ValueError("histogram bins must be an integer from 1 through 10000")
    for name, value in (
        ("width", width),
        ("height", height),
        ("font_size", font_size),
        ("dpi", dpi),
    ):
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ValueError(f"{name} must be a positive finite number")
    if width * dpi * height * dpi > 40_000_000 or max(width, height) * dpi > 32767:
        raise ValueError("figure exceeds 40 million pixels or 32767 pixels per side")
    try:
        import matplotlib as mpl
        from matplotlib.figure import Figure
    except ImportError as exc:
        raise ValueError(
            "figure export requires Matplotlib; install the analysis extra"
        ) from exc
    opt = {
        "kind": kind,
        "metric": metric,
        "step": "all" if kind in CURVES else step,
        "bins": bins,
        "xscale": xscale,
        "yscale": yscale,
        "parameter": parameter,
        "parameter_y": parameter_y,
        "aggregate": aggregate,
        "interval": interval,
        "confidence": confidence,
        "bootstrap_seed": bootstrap_seed,
        "n_resamples": n_resamples,
        "xlabel": xlabel,
        "ylabel": ylabel,
        "title": title,
        "width": width,
        "height": height,
        "dpi": dpi,
        "font_family": font_family,
        "font_size": font_size,
    }
    rows = _observations(Path(project), ids, metric, step, kind in CURVES)
    with mpl.rc_context(
        {"font.family": font_family, "font.size": font_size, "text.usetex": False}
    ):
        figure = Figure(figsize=(width, height), dpi=dpi, layout="constrained")
        ax = figure.subplots()
        ax.set(xscale=xscale, yscale=yscale)
        if kind in CURVES:
            xdefault, ydefault, derived = _curves(ax, rows, opt)
        elif kind in DISTRIBUTIONS:
            xdefault, ydefault, derived = _distributions(ax, rows, opt)
        else:
            xdefault, ydefault, derived = _factors(ax, rows, opt)
        ax.set(xlabel=xlabel or xdefault, ylabel=ylabel or ydefault)
        if title:
            ax.set_title(title)
        manifest = {
            "schema": 1,
            "selection": "explicit run IDs",
            "matplotlib": mpl.__version__,
            "analysis": opt,
            "axis_labels": [ax.get_xlabel(), ax.get_ylabel()],
            "runs": rows,
            "derived": derived,
        }
        return _save(figure, output, manifest, fmt)
