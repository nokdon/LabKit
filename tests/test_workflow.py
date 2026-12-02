"""Public CLI and run records, from a separate researcher project."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from labkit.cli import main

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


@pytest.fixture
def cli(tmp_path, capsys):
    shutil.copytree(EXAMPLES, tmp_path / "examples")

    def call(*args, expected=0):
        status = main(["--project", str(tmp_path), *args])
        output = capsys.readouterr()
        assert status == expected, output
        return json.loads(output.out) if output.out else None

    return call


def test_researcher_workflow(cli, tmp_path):
    spec = "examples/monte_carlo.yaml"
    preview = cli("run", spec, "--dry-run", "--preview")
    assert len(preview["runs"]) == preview["planned"] == 8
    assert not (tmp_path / ".labkit").exists()
    cli("init")
    batch = cli("sweep", spec, "--enqueue")["batch_id"]
    assert {row["state"] for row in cli("queue")} == {"QUEUED"}
    runs = cli("work", "--batch", batch, "--jobs", "2")["runs"]
    assert len(runs) == 8 and all(row["state"] == "SUCCEEDED" for row in runs)
    summary = cli(
        "stats",
        batch,
        "--metric",
        "area",
        "--step",
        "last",
        "--method",
        "mean",
        "--method",
        "t_ci",
    )
    for group in summary["groups"]:
        assert group["statistics"]["n"] == 4
        assert 2.8 < group["statistics"]["results"]["mean"] < 3.5
    first = runs[0]["id"]
    orig = cli("inspect", first)
    assert orig["config"] == preview["runs"][0]
    comparison = cli("reproduce", first)
    child = comparison["right"]["run_id"]
    assert first != child and comparison["configuration_diff"] == {}
    assert (
        comparison["left"]["latest_observed"] == comparison["right"]["latest_observed"]
    )
    assert cli("inspect", child)["parent_run"] == first
    assert cli("compare", first, runs[-1]["id"])["configuration_diff"][
        "/parameters/sample_size"
    ] == {"left": 1000, "right": 10000}


def test_resume_and_failed_reporting(cli, tmp_path):
    result = cli("run", "examples/recovery.yaml", expected=1)
    run_id = result["runs"][0]["id"]
    assert result["runs"][0]["state"] == "FAILED"
    summary = cli(
        "stats",
        result["batch_id"],
        "--metric",
        "finished",
        "--step",
        "last",
        "--method",
        "mean",
        "--missing",
        "omit",
    )
    assert (
        summary["states"] == {"FAILED": 1}
        and summary["groups"][0]["statistics"]["n"] == 0
    )
    assert (
        cli("work")["runs"] == []
    )  # prior failures don't change this invocation's status
    resumed = cli("retry", run_id, "--resume", "progress.txt")
    assert [a["state"] for a in resumed["attempts"]] == ["FAILED", "SUCCEEDED"]
    assert (
        tmp_path / ".labkit" / "runs" / run_id / "attempts/1/stderr.log"
    ).read_text().count("Tutorial failure") >= 1


def test_package_entrypoint():
    p = subprocess.run(
        [sys.executable, "-m", "labkit", "--help"], capture_output=True, text=True
    )
    assert p.returncode == 0 and "sweep" in p.stdout
