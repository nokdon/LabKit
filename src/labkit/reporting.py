"""Portable, attributable exports for a run or an entire submitted design."""

from __future__ import annotations

import csv
import hashlib
import html
import json
import os
import re
import tempfile
from urllib.parse import quote
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

from . import execution, results, tracking


@contextmanager
def _destination(path: Path):
    # Publish a complete new file atomically and never replace an existing report.
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=path.parent, mode="w", encoding="utf-8", newline="", delete=False
    ) as out:
        temporary = Path(out.name)
        try:
            yield out
            out.flush()
            os.fsync(out.fileno())
            os.link(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def _records(project, run):
    if not run["attempts"]:
        return
    for attempt in run["attempts"]:
        view = {**run, "state": attempt["state"], "attempts": [attempt]}
        for event in results.metric_events(project, view):
            for key, value in event["metrics"].items():
                yield [attempt["number"], attempt["state"], event["step"], key, value]


def _snapshot(project, run):
    env = results.environment(project, run)
    artifacts = []
    for attempt in run["attempts"]:
        folder = results.attempt_path(project, run, attempt["number"])
        if attempt["state"] == "SUCCEEDED":
            tracking.verify_outputs(folder, run["config"])
        artifacts.extend(
            {"attempt": attempt["number"], **item}
            for item in tracking.inventory(folder)
        )
    return dict(
        id=run["id"],
        batch_id=run["batch_id"],
        parent_run=run["parent_run"],
        state=run["state"],
        seed=run["seed"],
        error=run["error"],
        config=run["config"],
        attempts=run["attempts"],
        environment=env,
        artifacts=artifacts,
    )


def _tex(value):
    replace = {
        "\\": r"\textbackslash{}",
        "&": r"\&",
        "%": r"\%",
        "$": r"\$",
        "#": r"\#",
        "_": r"\_",
        "{": r"\{",
        "}": r"\}",
        "~": r"\textasciitilde{}",
        "^": r"\textasciicircum{}",
    }
    return "".join(replace.get(c, c) for c in str(value))


def _md(value):
    return html.escape(str(value)).replace("|", r"\|").replace("\n", " ")


def export(
    project: Path,
    target: str,
    *,
    output: Path,
    format: str,
    metric=None,
    step=None,
    methods=(),
    missing="error",
    confidence=0.95,
    bootstrap_seed=None,
    quantile=0.5,
    n_resamples=9999,
    figures=(),
) -> dict:
    if format not in ("json", "csv", "latex", "markdown"):
        raise ValueError(f"unknown export format {format}")
    output = Path(output)
    storage = Path(project).resolve() / ".labkit"
    destination = output.parent.resolve()
    if destination.is_relative_to(storage) and not destination.is_relative_to(
        storage / "reports"
    ):
        raise ValueError(
            "choose a report destination outside tracking storage or inside .labkit/reports"
        )
    rows = execution.list_runs(project, target)
    scope = "batch" if rows else "run"
    runs = (
        [execution.inspect_run(project, row["id"]) for row in rows]
        if rows
        else [execution.inspect_run(project, target)]
    )
    batch = runs[0]["batch_id"]
    from .remote import require_complete_batch

    require_complete_batch(project, batch)
    stats = None
    if methods or metric is not None or step is not None:
        if scope != "batch" or not methods or metric is None or step is None:
            raise ValueError(
                "statistical exports require a batch ID, --metric, --step and at least one --method"
            )
        if format == "csv":
            raise ValueError(
                "CSV exports long-form observations; use JSON, Markdown or LaTeX for selected statistics"
            )
        stats = results.batch_analysis(
            project,
            batch,
            metric=metric,
            step=step,
            methods=list(methods),
            missing=missing,
            confidence=confidence,
            bootstrap_seed=bootstrap_seed,
            quantile=quantile,
            n_resamples=n_resamples,
        )
    states = dict(Counter(run["state"] for run in runs))
    manifest = dict(
        schema_version=1,
        scope=scope,
        target=target,
        batch_id=batch,
        planned_in_batch=len(execution.list_runs(project, batch)),
        selected=len(runs),
        states=states,
        description=runs[0]["config"]["description"],
        statistics=stats,
        limitations="Only recorded observations and captured environment fields are available. No imputation or smoothing.",
    )
    manifest["figures"] = []
    selected_ids = {r["id"] for r in runs}
    for path in map(Path, figures):
        if format == "csv":
            raise ValueError(
                "figure references require a JSON, Markdown or LaTeX report"
            )
        with path.open("rb") as stream:
            checksum = hashlib.file_digest(stream, "sha256").hexdigest()
        sidecar = json.loads(path.with_name(path.name + ".json").read_bytes())
        if (
            not isinstance(sidecar, dict)
            or sidecar.get("schema") != 1
            or not isinstance(sidecar.get("runs"), list)
        ):
            raise ValueError(f"invalid LabKit figure manifest for {path}")
        sources = set()
        for item in sidecar["runs"]:
            if not isinstance(item, dict) or not isinstance(item.get("run_id"), str):
                raise ValueError(f"invalid source run in figure manifest for {path}")
            sources.add(item["run_id"])
        if (
            not sources
            or sources - selected_ids
            or sidecar.get("image_sha256") != checksum
        ):
            raise ValueError(
                "figure hash or source run selection differs from the requested report"
            )
        manifest["figures"].append(
            dict(
                path=os.path.relpath(path, output.parent),
                sha256=checksum,
                source_ids=sorted(sources),
            )
        )
    with _destination(output) as out:
        if format == "json":
            # Stream complete runs one at a time; large artifact payloads remain on disk.
            out.write(json.dumps(manifest, allow_nan=False)[:-1] + ', "runs": [')
            for i, run in enumerate(runs):
                if i:
                    out.write(",\n")
                out.write(
                    json.dumps(_snapshot(project, run), allow_nan=False)[:-1]
                    + ', "metric_rows": ['
                )
                for j, record in enumerate(_records(project, run)):
                    if j:
                        out.write(",")
                    out.write(
                        json.dumps(
                            dict(
                                zip(
                                    (
                                        "attempt",
                                        "attempt_state",
                                        "step",
                                        "metric",
                                        "value",
                                    ),
                                    record,
                                )
                            ),
                            allow_nan=False,
                        )
                    )
                out.write("]}")
            out.write("]}\n")
        elif format == "csv":
            writer = csv.writer(out)
            writer.writerow(
                [
                    "batch_id",
                    "run_id",
                    "run_state",
                    "seed",
                    "parameters",
                    "attempt",
                    "attempt_state",
                    "step",
                    "metric",
                    "value",
                ]
            )
            for run in runs:
                prefix = [
                    batch,
                    run["id"],
                    run["state"],
                    run["seed"],
                    json.dumps(run["config"]["parameters"], sort_keys=True),
                ]
                # Include a blank observation for each attempt without measurements.
                for attempt in run["attempts"] or [None]:
                    view = (
                        {**run, "attempts": [attempt]}
                        if attempt
                        else {**run, "attempts": []}
                    )
                    count = 0
                    for record in _records(project, view):
                        writer.writerow([*prefix, *record])
                        count += 1
                    if not count:
                        writer.writerow(
                            [
                                *prefix,
                                attempt["number"] if attempt else "",
                                attempt["state"] if attempt else "",
                                "",
                                "",
                                "",
                            ]
                        )
        else:
            _technical_table(out, project, runs, manifest, format)
        # Optimistic snapshot validation. Terminal attempts are immutable. If a
        # run changed during streaming, discard the staged report before publish.
        if any(execution.inspect_run(project, run["id"]) != run for run in runs):
            raise ValueError(
                "run state changed during export; retry for a consistent report"
            )
    with output.open("rb") as file:
        sha256 = hashlib.file_digest(file, "sha256").hexdigest()
    return dict(
        path=str(output),
        sha256=sha256,
        format=format,
        selected=len(runs),
        states=states,
    )


def _tex_wrapped(value):
    """Allow breaks in long escaped tokens without altering their printed characters."""
    pieces = []
    for token in re.split(r"(\s+)", str(value)):
        if len(token) <= 12 or token.isspace():
            pieces.append(_tex(token))
        else:
            pieces.append(
                r"\allowbreak{}".join(
                    _tex(token[i : i + 6]) for i in range(0, len(token), 6)
                )
            )
    return "".join(pieces)


def _latex_table(out, headers, rows, widths):
    # Fixed-width paragraphs and explicit inter-column glue fit the surrounding
    # linewidth. Short blocks let plain LaTeX paginate without longtable.
    align = (
        r"@{}"
        + r"@{\hspace{.015\linewidth}}".join(
            "p{" + str(width) + r"\linewidth}" for width in widths
        )
        + r"@{}"
    )

    def write_row(cells, heading=False):
        contents = []
        for cell in cells:
            text = _tex_wrapped(cell)
            if heading:
                text = r"\textbf{" + text + "}"
            contents.append(r"{\raggedright " + text + r"\par}")
        out.write(" & ".join(contents) + r" \\" + "\n")

    count = 0
    for row in rows:
        if count % 12 == 0:
            if count:
                out.write(r"\end{tabular}\par" + "\n")
            out.write(r"\par\smallskip\noindent\begin{tabular}{" + align + "}\n")
            write_row(headers, heading=True)
            out.write(r"\hline" + "\n")
        write_row(row)
        count += 1
    if count:
        out.write(r"\end{tabular}\par\smallskip" + "\n")
    else:
        out.write(r"\par No recorded rows.\par" + "\n")


def _technical_table(out, project, runs, manifest, fmt):
    md = fmt == "markdown"

    def table(headers, rows, widths):
        if not md:
            _latex_table(out, headers, rows, widths)
            return
        out.write(
            "\n| "
            + " | ".join(headers)
            + " |\n| "
            + " | ".join(["---"] * len(headers))
            + " |\n"
        )
        for row in rows:
            out.write("| " + " | ".join(map(_md, row)) + " |\n")
        out.write("\n")

    title = runs[0]["config"]["name"]
    if not md:
        out.write(r"\begingroup\raggedright" + "\n")
    out.write(
        ("# " + _md(title)) if md else (r"\section*{" + _tex_wrapped(title) + "}")
    )
    esc = _md if md else _tex_wrapped
    out.write("\n\n" + esc(manifest["description"]) + "\n\n")
    out.write(
        esc(
            f"Planned in batch {manifest['planned_in_batch']}. Selected {len(runs)}. States {manifest['states']}."
        )
        + "\n"
    )
    info = []
    endpoints = []
    for run in runs:
        env = results.environment(project, run) or {}
        info.append(
            [
                run["id"],
                run["seed"],
                run["state"],
                json.dumps(run["config"]["parameters"], sort_keys=True),
                env.get("git", {}).get("commit") or "unavailable",
                env.get("python", {}).get("version", "unavailable").split()[0],
                run["error"] or "",
            ]
        )
        latest = {}
        for attempt, state, step, metric, value in _records(project, run):
            latest[attempt, metric] = [run["id"], attempt, state, metric, step, value]
        endpoints.extend(latest.values())
    if md:
        table(
            [
                "Source run",
                "Seed",
                "State",
                "Parameters",
                "Git commit",
                "Python",
                "Failure",
            ],
            info,
            (),
        )
    else:
        out.write(r"\subsection*{Source runs}" + "\n")
        for number, (
            identifier,
            seed,
            state,
            parameters,
            commit,
            version,
            failure,
        ) in enumerate(info, 1):
            out.write(
                r"\smallskip\noindent\textbf{Run R"
                + str(number)
                + r"} \quad "
                + _tex_wrapped(f"Seed {seed}. {state}. Python {version}.")
                + r"\par"
                + "\n"
            )
            out.write(
                r"\noindent Source run \texttt{" + _tex(identifier) + r"}\par" + "\n"
            )
            for label, value in (
                ("Parameters", parameters),
                ("Git commit", commit),
                ("Failure", failure),
            ):
                if value:
                    out.write(
                        r"\noindent "
                        + label
                        + " "
                        + _tex_wrapped(value)
                        + r"\par"
                        + "\n"
                    )
        out.write(r"\subsection*{Observations}" + "\n")
    out.write(esc("Last recorded observation per metric and attempt.") + "\n")
    if md:
        table(
            ["Source run", "Attempt", "Attempt state", "Metric", "Step", "Value"],
            endpoints,
            (),
        )
    else:
        refs = {row[0]: f"R{i}" for i, row in enumerate(info, 1)}
        table(
            ["Run/try", "State", "Metric", "Step", "Value"],
            (
                [f"{refs[identifier]}/{attempt}", state, metric, step, value]
                for identifier, attempt, state, metric, step, value in endpoints
            ),
            (0.13, 0.22, 0.23, 0.11, 0.23),
        )
    if manifest["statistics"]:
        stats = manifest["statistics"]
        out.write(
            esc(f"Selected metric {stats['metric']}, step {stats['step']}.") + "\n"
        )
        for group in stats["groups"]:
            summary = group["statistics"]
            if md:
                out.write(
                    esc(
                        f"Parameters {group['parameters']}. Methodology {summary['methodology']}."
                    )
                    + "\n"
                )
            else:
                out.write(
                    r"\par\smallskip\noindent\textbf{Parameters} "
                    + esc(json.dumps(group["parameters"], sort_keys=True))
                    + r"\par"
                    + "\n"
                )
                choices = ", ".join(
                    f"{key}={json.dumps(value)}"
                    for key, value in summary["methodology"].items()
                )
                out.write(
                    r"\noindent\textbf{Methodology} " + esc(choices) + r"\par" + "\n"
                )
            table(
                ["Method", "Estimate", "Used", "Missing", "Unavailable reason"],
                (
                    [
                        method,
                        value,
                        summary["n"],
                        summary["n_missing"],
                        summary["unavailable"].get(method, ""),
                    ]
                    for method, value in summary["results"].items()
                ),
                (0.19, 0.29, 0.10, 0.12, 0.22),
            )
    else:
        out.write(esc("No statistical procedures requested.") + "\n")
    for figure in manifest["figures"]:
        if md:
            out.write(
                "\n[Figure]("
                + quote(figure["path"], safe="/")
                + ") · SHA-256 "
                + figure["sha256"]
                + "\n"
            )
        else:
            out.write(
                esc(f"Figure {figure['path']}. SHA-256 {figure['sha256']}.") + "\n"
            )
    out.write("\n" + esc(manifest["limitations"]) + "\n")
    if not md:
        out.write(r"\par\endgroup" + "\n")
