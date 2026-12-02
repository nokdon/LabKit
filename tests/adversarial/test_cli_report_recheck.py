"""Second-pass command and artifact publication checks on disposable projects."""

import json
from concurrent.futures import ThreadPoolExecutor

from labkit import config, execution, reporting
from labkit.cli import main


def _enqueue(project, name, source):
    path = project / (name + ".py")
    path.write_text(source)
    design = config.plan({"name": name, "entrypoint": path.name}, project)
    return execution.submit(project, design.runs())


def test_work_reports_every_new_failure_it_dispatches(tmp_path, monkeypatch, capsys):
    _enqueue(tmp_path, "ok", "pass")
    drain = execution.drain

    def late_submission(*args, **kwargs):
        _enqueue(tmp_path, "late", "raise RuntimeError('expected')")
        return drain(*args, **kwargs)

    monkeypatch.setattr(execution, "drain", late_submission)
    code = main(["--project", str(tmp_path), "work"])
    response = json.loads(capsys.readouterr().out)
    first, late = execution.list_runs(tmp_path)
    assert first["state"] == "SUCCEEDED"
    if late["state"] == "QUEUED":
        assert code == 0
    else:
        assert late["state"] == "FAILED"
        assert code == 1
        assert {r["id"] for r in response["runs"]} == {first["id"], late["id"]}


def test_overlapping_report_publication_preserves_winner(tmp_path):
    batch = _enqueue(tmp_path, "ok", "pass")
    execution.drain(tmp_path, batch_id=batch)
    target = tmp_path / "report.json"
    with ThreadPoolExecutor(2) as pool:
        entries = [
            pool.submit(reporting.export, tmp_path, batch, output=target, format="json")
            for _ in range(2)
        ]
        errors = [future.exception() for future in entries]
    assert sum(isinstance(e, FileExistsError) for e in errors) == 1
    assert errors.count(None) == 1
    document = json.loads(target.read_text())
    assert document["states"] == {"SUCCEEDED": 1}
    assert document["runs"][0]["attempts"][0]["state"] == "SUCCEEDED"
