import csv
import json

import pytest

from labkit import config, execution
from labkit.cli import main
from labkit.reporting import export


@pytest.fixture
def study(tmp_path):
    (tmp_path / "entry.py").write_text(
        "from labkit import Experiment\nwith Experiment.from_environment() as e:\n"
        "    e.log(step=0,metrics={'gain_%':e.seed})\n"
        "    e.log(step=1,metrics={'gain_%':e.seed+1})\n"
    )
    design = config.plan(
        dict(name="escape_1", entrypoint="entry.py", seeds=[1, 3], metrics=["gain_%"]),
        tmp_path,
    )
    batch = execution.submit(tmp_path, design.runs())
    execution.drain(tmp_path, batch_id=batch)
    return batch


def test_exports_and_exclusive_publication(study, tmp_path, capsys):
    run, other = execution.list_runs(tmp_path, study)
    path = tmp_path / "observations.csv"
    assert (
        main(
            [
                "--project",
                str(tmp_path),
                "export",
                study,
                "--format",
                "csv",
                "--output",
                str(path),
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["selected"] == 2
    with path.open() as file:
        rows = list(csv.DictReader(file))
    assert [(r["run_id"], r["seed"], r["step"], r["value"]) for r in rows] == [
        (r["id"], str(r["seed"]), str(s), str(r["seed"] + s))
        for r in (run, other)
        for s in (0, 1)
    ]
    for fmt in ("json", "latex", "markdown"):
        p = tmp_path / f"report.{fmt}"
        export(
            tmp_path,
            study,
            format=fmt,
            output=p,
            metric="gain_%",
            methods=["mean", "t_ci"],
            step="1",
        )
        body = p.read_text()
        assert run["id"] in body and other["id"] in body
        if fmt == "json":
            info = json.loads(body)
            assert info["statistics"]["groups"][0]["statistics"]["results"]["mean"] == 3
            assert (
                len(info["runs"][0]["metric_rows"]) == 2
                and info["runs"][0]["environment"]["python"]
            )
        if fmt == "latex":
            assert r"gain\_\%" in body and r"\begin{tabular}" in body
        with pytest.raises(FileExistsError):
            export(tmp_path, study, format=fmt, output=p)
        assert p.read_text() == body


def test_failed_empty_rows_and_tamper_detection(tmp_path):
    (tmp_path / "script.py").write_text("raise RuntimeError('expected')\n")
    batch = execution.submit(
        tmp_path,
        config.plan({"entrypoint": "script.py", "name": "failure"}, tmp_path).runs(),
    )
    execution.drain(tmp_path, batch_id=batch)
    output = tmp_path / "fail.csv"
    export(tmp_path, batch, output=output, format="csv")
    with output.open() as stream:
        (row,) = list(csv.DictReader(stream))
    assert row["attempt_state"] == "FAILED" and row["value"] == ""
