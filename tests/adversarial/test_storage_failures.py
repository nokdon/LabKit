"""Inject storage errors at two publication boundaries without filling a device."""

import errno

import pytest

from labkit import config, execution, results, tracking
from labkit.cli import main


def test_partial_second_frozen_config_does_not_publish_batch(tmp_path, monkeypatch):
    (tmp_path / "main.py").write_text("pass")
    design = config.plan(
        {"name": "storage", "entrypoint": "main.py", "seeds": 2}, tmp_path
    )
    persist = execution._persist_config
    calls = 0

    def stop_after_prefix(path, body):
        nonlocal calls
        calls += 1
        if calls == 2:
            with path.open("xb") as file:
                file.write(body[:16])
            raise OSError(
                errno.ENOSPC, "simulated full volume during frozen config write"
            )
        persist(path, body)

    with monkeypatch.context() as patch:
        patch.setattr(execution, "_persist_config", stop_after_prefix)
        with pytest.raises(OSError) as exc:
            execution.submit(tmp_path, design.runs())
    assert exc.value.errno == errno.ENOSPC
    assert execution.list_runs(tmp_path) == []
    execution.drain(tmp_path)
    assert execution.list_runs(tmp_path) == []
    batch = execution.submit(tmp_path, design.runs())
    execution.drain(tmp_path, batch_id=batch)
    assert [r["state"] for r in execution.list_runs(tmp_path, batch)] == [
        "SUCCEEDED",
        "SUCCEEDED",
    ]


def test_failed_output_publication_preserves_previous_file_and_verify_detects_edit(
    tmp_path, capsys
):
    (tmp_path / "main.py").write_text(
        "import errno\n"
        "from pathlib import Path\n"
        "from labkit import Experiment, tracking\n"
        "with Experiment.from_environment() as e:\n"
        "    e.save_artifact('first.txt', b'first')\n"
        "    write = tracking.write_json\n"
        "    def fail_manifest(path, value):\n"
        "        if path.name == 'outputs.json' and not Path('enough-space').exists():\n"
        "            raise OSError(errno.ENOSPC, 'simulated full volume during manifest publication')\n"
        "        return write(path, value)\n"
        "    tracking.write_json = fail_manifest\n"
        "    e.save_artifact('second.txt', b'second')\n"
    )
    design = config.plan(
        {
            "name": "outputs",
            "entrypoint": "main.py",
            "artifacts": ["first.txt", "second.txt"],
        },
        tmp_path,
    )
    batch = execution.submit(tmp_path, design.runs())
    execution.drain(tmp_path, batch_id=batch)
    (row,) = execution.list_runs(tmp_path)
    run = execution.inspect_run(tmp_path, row["id"])
    failed = results.attempt_path(tmp_path, run)
    assert run["state"] == "FAILED" and run["attempts"][0]["exit_code"] != 0
    assert "simulated full volume" in (failed / "stderr.log").read_text()
    assert [r["name"] for r in tracking.inventory(failed)] == ["first.txt"]
    assert (failed / "artifacts" / "first.txt").read_bytes() == b"first"
    assert not (failed / "verified.json").exists()

    (tmp_path / "enough-space").touch()
    execution.retry(tmp_path, run["id"])
    execution.drain(tmp_path, run_id=run["id"])
    completed = execution.inspect_run(tmp_path, run["id"])
    assert [a["state"] for a in completed["attempts"]] == ["FAILED", "SUCCEEDED"]
    verify = ["--project", str(tmp_path), "verify", run["id"]]
    assert main(verify) == 0
    capsys.readouterr()
    output = results.attempt_path(tmp_path, completed) / "artifacts" / "first.txt"
    output.chmod(0o600)
    output.write_bytes(b"other")
    assert main(verify) == 2
    assert "checksum mismatch" in capsys.readouterr().err
    assert (failed / "artifacts" / "first.txt").read_bytes() == b"first"
