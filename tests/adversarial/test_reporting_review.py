"""Cross-check public analysis and export operations on temporary local attempts."""

import csv
import json

import pytest

from labkit import config, dashboard, execution, reporting, results, tracking
from labkit.cli import main


def _design(project, *, source, **fields):
    script = project / "experiment.py"
    script.write_text(source)
    design = config.plan(
        {"name": "review", "entrypoint": script.name, **fields}, project
    )
    return execution.submit(project, design.runs())


RECORD = """from labkit import Experiment
with Experiment.from_environment() as e:
    e.log(step=1,metrics={'m':3})
"""


def test_report_destination_preserves_scientific_evidence(tmp_path):
    batch = _design(tmp_path, source=RECORD)
    execution.drain(tmp_path, batch_id=batch)
    (row,) = execution.list_runs(tmp_path, batch)
    run = execution.inspect_run(tmp_path, row["id"])
    attempt = results.attempt_path(tmp_path, run)
    with pytest.raises(ValueError):
        reporting.export(
            tmp_path,
            row["id"],
            format="csv",
            output=attempt / "artifacts" / "report.csv",
        )
    assert not (attempt / "artifacts" / "report.csv").exists()
    tracking.verify_outputs(attempt, run["config"])


def test_dashboard_and_cli_pairing_apply_identical_source_checks(tmp_path):
    batch = _design(tmp_path, source=RECORD, sweep={"condition": [1, 2]}, seeds=[42])
    first, second = [r["id"] for r in execution.list_runs(tmp_path, batch)]
    execution.drain(tmp_path, run_id=first)
    (tmp_path / "experiment.py").write_text(RECORD + "# Source revision changed\n")
    execution.drain(tmp_path, run_id=second)
    with pytest.raises(ValueError, match="source|environment"):
        results.contrast(
            tmp_path,
            [first],
            [second],
            metric="m",
            step="last",
            design="paired",
            methods=["mean_difference"],
        )
    query = {
        "batch": batch,
        "left": first,
        "right": second,
        "metric": "m",
        "step": "last",
        "method": "mean_difference",
    }
    with pytest.raises(ValueError, match="source|environment"):
        dashboard._response(tmp_path, "/api/pairs", query)


def test_failed_measurements_retries_and_reproduction(tmp_path):
    source = (
        RECORD
        + """
from pathlib import Path
if not Path('allow').exists():
    raise RuntimeError('fixture failure after measurement')
"""
    )
    batch = _design(tmp_path, source=source)
    execution.drain(tmp_path, batch_id=batch)
    (run,) = execution.list_runs(tmp_path, batch)
    assert run["state"] == "FAILED"
    rid = run["id"]
    with pytest.raises(ValueError, match="missing"):
        reporting.export(
            tmp_path,
            batch,
            output=tmp_path / "missing.json",
            format="json",
            metric="m",
            step="last",
            methods=["mean"],
        )
    assert not (tmp_path / "missing.json").exists()
    stats = results.batch_analysis(
        tmp_path, batch, metric="m", step="last", methods=["mean"], missing="omit"
    )
    assert stats["groups"][0]["statistics"]["n"] == 0
    (tmp_path / "allow").touch()
    execution.retry(tmp_path, rid)
    execution.drain(tmp_path, run_id=rid)
    original = execution.inspect_run(tmp_path, rid)
    clone_batch = execution.submit(tmp_path, [original["config"]], parent_run=rid)
    execution.drain(tmp_path, batch_id=clone_batch)
    (clone,) = execution.list_runs(tmp_path, clone_batch)
    for fmt in ("csv", "json", "latex", "markdown"):
        out = tmp_path / f"report.{fmt}"
        export = reporting.export(tmp_path, batch, output=out, format=fmt)
        assert export["selected"] == 1 and export["states"] == {"SUCCEEDED": 1}
        if fmt == "csv":
            with out.open() as stream:
                records = list(csv.DictReader(stream))
            assert [
                (r["attempt"], r["attempt_state"], r["value"]) for r in records
            ] == [("1", "FAILED", "3"), ("2", "SUCCEEDED", "3")]
        else:
            body = out.read_text()
            assert "SUCCEEDED" in body and "FAILED" in body and rid in body
    out = tmp_path / "clone.json"
    reporting.export(tmp_path, clone["id"], output=out, format="json")
    assert json.loads(out.read_text())["runs"][0]["parent_run"] == rid


def test_invalid_cli_method_or_step_produces_no_report(tmp_path, capsys):
    batch = _design(tmp_path, source=RECORD)
    execution.drain(tmp_path, batch_id=batch)
    for step, method in [("1.2", "mean"), ("last", "typo")]:
        out = tmp_path / "invalid.tex"
        status = main(
            [
                "--project",
                str(tmp_path),
                "export",
                batch,
                "--output",
                str(out),
                "--format",
                "latex",
                "--metric",
                "m",
                "--step",
                step,
                "--method",
                method,
            ]
        )
        assert status == 2 and not out.exists()
        assert "labkit:" in capsys.readouterr().err


def test_statistical_export_and_rows_share_snapshot(tmp_path, monkeypatch):
    batch = _design(tmp_path, source=RECORD)
    out = tmp_path / "cohort.json"
    inspect = execution.inspect_run
    advanced = False

    def inspect_while_queue_advances(project, run_id):
        nonlocal advanced
        snapshot = inspect(project, run_id)
        if not advanced:
            advanced = True
            execution.drain(project, batch_id=batch)
        return snapshot

    monkeypatch.setattr(execution, "inspect_run", inspect_while_queue_advances)
    try:
        reporting.export(
            tmp_path,
            batch,
            output=out,
            format="json",
            metric="m",
            step="last",
            methods=["mean"],
            missing="omit",
        )
    except (ValueError, RuntimeError) as exc:
        assert "chang" in str(exc).lower() and not out.exists()
    else:
        body = json.loads(out.read_text())
        assert body["states"] == body["statistics"]["states"]
        (row,) = body["runs"]
        estimate = body["statistics"]["groups"][0]["statistics"]
        assert estimate["n"] == int(row["state"] == "SUCCEEDED")
        assert estimate["results"]["mean"] == (
            3 if row["state"] == "SUCCEEDED" else None
        )


def test_cli_malformed_figure_manifest_is_actionable(tmp_path, capsys):
    batch = _design(tmp_path, source=RECORD)
    image = tmp_path / "curve.png"
    image.touch()
    (tmp_path / "curve.png.json").write_text("{}")
    output = tmp_path / "summary.md"
    code = main(
        [
            "--project",
            str(tmp_path),
            "export",
            batch,
            "--format",
            "markdown",
            "--output",
            str(output),
            "--figure",
            str(image),
        ]
    )
    assert code == 2 and not output.exists()
    assert "figure" in capsys.readouterr().err.lower()
