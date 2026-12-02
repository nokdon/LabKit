"""Alternate record-mutation check authored independently of the importer."""

import pytest
from labkit import execution, remote_evidence
from .test_snapshots_evidence import remote_result


def test_repeated_sync_preserves_terminal_timestamps(tmp_path, remote_result):
    args, _, _ = remote_result
    local = tmp_path / "offline-record"
    remote_evidence.sync(local, **args)
    with execution._connection(local, write=True) as db:
        db.execute(
            "UPDATE attempts SET finished_at='2001-01-01T00:00:00+00:00' WHERE run_id=? AND number=1",
            (args["run_id"],),
        )
    with pytest.raises(ValueError):
        remote_evidence.sync(local, **args)
    with pytest.raises(ValueError):
        remote_evidence.verify_import(local, args["run_id"])


def test_cli_refuses_lost_import_marker(tmp_path, remote_result, capsys):
    from labkit.cli import main

    args, _, _ = remote_result
    local = tmp_path / "offline-record"
    remote_evidence.sync(local, **args)
    assert main(["--project", str(local), "verify", args["run_id"]]) == 0
    capsys.readouterr()
    with execution._connection(local, write=True) as db:
        db.execute("DELETE FROM remote_imports WHERE run_id=?", (args["run_id"],))
    assert main(["--project", str(local), "verify", args["run_id"]]) != 0
    assert "import" in capsys.readouterr().err
