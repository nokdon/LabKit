"""Independent, black-box checks of the statistical path from script to report."""

import json
import sqlite3

import pytest

from labkit import execution, reporting, results
from labkit.config import plan
from labkit.statistics import compare_samples


def submit(tmp_path, source, **options):
    (tmp_path / "main.py").write_text(source)
    design = plan(dict(name="audit", entrypoint="main.py", **options), tmp_path)
    return execution.submit(tmp_path, design.runs())


def summarize(tmp_path, batch, **options):
    return results.batch_analysis(
        tmp_path, batch, metric="x", methods=["mean"], **options
    )


WRITE_X = """from labkit import Experiment
with Experiment.from_environment() as exp:
    exp.log(step=1, metrics={"x": 1 + exp.seed})
"""


def test_exact_unpaired_contrast_of_large_baselines():
    # Both binary64 values are exact integers. Analytically the two sample means
    # differ by 1; subtracting means rounded separately loses the entire effect.
    compared = compare_samples(
        {3: 1e16, 5: 1e16 + 2},
        {7: 1e16, 9: 1e16},
        design="unpaired",
        methods=["mean_difference", "effect_size", "t_ci"],
    )
    values = compared["results"]
    assert values["mean_difference"] == 1
    assert values["effect_size"] == pytest.approx(1)
    assert sum(values["t_ci"]) / 2 == pytest.approx(1)


def test_analysis_rejects_modified_success_evidence(tmp_path):
    b = submit(tmp_path, WRITE_X, seeds=2, metrics=["x"])
    execution.drain(tmp_path, batch_id=b)
    first, _ = execution.list_runs(tmp_path)
    info = execution.inspect_run(tmp_path, first["id"])
    path = results.attempt_path(tmp_path, info) / "environment.json"
    changed = json.loads(path.read_bytes())
    changed["python"]["version"] = "modified"
    path.write_text(json.dumps(changed))
    with pytest.raises(ValueError, match="checksum"):
        summarize(tmp_path, b, step="last")


def test_export_cannot_reseal_lost_receipt(tmp_path):
    b = submit(tmp_path, WRITE_X, metrics=["x"])
    execution.drain(tmp_path, batch_id=b)
    run = execution.list_runs(tmp_path)[0]["id"]
    folder = results.attempt_path(tmp_path, execution.inspect_run(tmp_path, run))
    (folder / "verified.json").unlink()
    (folder / "metrics.jsonl").write_text('{"step":1,"metrics":{"x":2000}}\n')
    output = tmp_path / "export.json"
    with pytest.raises(ValueError, match="receipt"):
        reporting.export(tmp_path, run, output=output, format="json")
    assert not output.exists()
    assert not (folder / "verified.json").exists()


def test_detect_incompatible_captured_sources(tmp_path):
    b = submit(tmp_path, WRITE_X, seeds=2, metrics=["x"])
    first, second = execution.list_runs(tmp_path)
    execution.drain(tmp_path, run_id=first["id"])
    (tmp_path / "main.py").write_text(WRITE_X.replace("1 + exp.seed", "2 * exp.seed"))
    execution.drain(tmp_path, run_id=second["id"])
    with pytest.raises(ValueError, match="source"):
        summarize(tmp_path, b, step="last")


@pytest.mark.parametrize("step", [True, 1.1])
def test_do_not_silently_change_endpoint(tmp_path, step):
    batch = submit(tmp_path, WRITE_X, metrics=["x"])
    with pytest.raises(ValueError, match="step"):
        summarize(tmp_path, batch, step=step)


def test_seed_evidence_matches_frozen_config(tmp_path):
    b = submit(tmp_path, WRITE_X, seeds=[5], metrics=["x"])
    with sqlite3.connect(tmp_path / ".labkit" / "queue.sqlite3") as db:
        db.execute("UPDATE runs SET seed=6")
    with pytest.raises(ValueError, match="seed"):
        execution.list_runs(tmp_path, b)


def test_group_comparison_preserves_nested_parameter_types(tmp_path):
    b = submit(tmp_path, WRITE_X, seeds=2, combinations=[{"x": [True]}, {"x": [1]}])
    rows = execution.list_runs(tmp_path, b)
    with pytest.raises(ValueError, match="identical resolved settings"):
        results.contrast(
            tmp_path,
            [rows[0]["id"], rows[3]["id"]],
            [rows[1]["id"]],
            metric="x",
            step=1,
            design="unpaired",
            methods=["mean_difference"],
        )
    comparison = results.compare_runs(tmp_path, rows[0]["id"], rows[2]["id"])
    assert comparison["configuration_diff"]


@pytest.mark.parametrize("fault", ["truncated metrics", "changed provenance"])
def test_plain_script_zero_exit_with_incomplete_outputs_is_failed(tmp_path, fault):
    op = (
        "(p / 'metrics.jsonl').write_text('{')"
        if fault == "truncated metrics"
        else "(p / 'environment.json').write_text('{}')"
    )
    script = (
        "import os; from pathlib import Path; p=Path(os.environ['LABKIT_ATTEMPT_DIR']); "
        + op
    )
    b = submit(tmp_path, script)
    execution.drain(tmp_path, batch_id=b)
    run = execution.list_runs(tmp_path, b)[0]
    assert run["state"] == "FAILED"
    (attempt,) = execution.inspect_run(tmp_path, run["id"])["attempts"]
    assert attempt["exit_code"] == 0
    assert "metrics" in attempt["error"] or "environment" in attempt["error"]
