"""Portable execution package and terminal evidence acceptance on a real host queue."""

import copy
import hashlib
import io
import os
import shutil
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from labkit import config, execution, remote_evidence as evidence, snapshots


def _design(project):
    project.mkdir()
    (project / "entry.py").write_text(
        "from pathlib import Path\n"
        "from labkit import Experiment\n"
        "with Experiment.from_environment() as e:\n"
        "    k = e.seed\n"
        "    Path('unregistered-scratch.dat').write_text('private scratch from attempt ' + e.attempt_dir.name)\n"
        "    e.save_checkpoint('seed.txt', str(k))\n"
        "    if e.attempt_dir.name == '1': raise ValueError('injected failure')\n"
        "    s = sum(i**2 for i in range(k+1))\n"
        "    e.log(metrics={'s':s})\n"
        "    e.save_artifact('sum.txt',str(s))\n"
    )
    return list(
        config.plan(
            {
                "name": "moment",
                "entrypoint": "entry.py",
                "seeds": [7],
                "metrics": ["s"],
                "retries": 1,
            },
            project,
        ).runs()
    )


def test_snapshot_is_explicit_reusable_verified_and_rejects_private_sources(tmp_path):
    project = tmp_path / "source"
    cfgs = _design(project)
    (project / "unrelated.dat").write_text("private")
    (project / "requirements.txt").write_text("PyYAML==6.0.4\n")
    (project / "matrix.bin").write_bytes(b"0123456789" * 100)
    kwargs = dict(inputs=["matrix.bin"], dependencies=["requirements.txt"])
    preview = snapshots.build(project, cfgs, cache=False, **kwargs)
    assert not (project / ".labkit").exists()
    manifest = snapshots.build(project, cfgs, **kwargs)
    assert manifest == preview
    assert {r["path"] for r in manifest["files"]} == {
        "entry.py",
        "requirements.txt",
        "matrix.bin",
    }
    digest = snapshots.digest(manifest)
    cache = project / ".labkit/remote"
    with ThreadPoolExecutor(4) as pool:
        copies = list(
            pool.map(lambda _: snapshots.materialize(cache, manifest, digest), range(4))
        )
    workspace = copies[0]
    assert all(p == workspace for p in copies)
    assert (workspace / "matrix.bin").read_bytes() == (
        project / "matrix.bin"
    ).read_bytes()
    (project / "matrix.bin").write_bytes(b"different data")
    assert snapshots.digest(snapshots.build(project, cfgs, **kwargs)) != digest
    os.chmod(workspace, 0o755)
    (workspace / "extra.py").write_text("pass")
    with pytest.raises(ValueError, match="unexpected"):
        snapshots.materialize(cache, manifest, digest)
    (project / "link").symlink_to(tmp_path / "outside")
    for name in (
        "/etc/passwd",
        "../anything",
        ".labkit/unrelated",
        "id_ed25519",
        "venv/bin/tool",
        "link",
    ):
        with pytest.raises(ValueError):
            snapshots.build(project, cfgs, files=[name])
    # Deliberately renamed credential material in a file the fixture explicitly declares.
    (project / "ordinary.txt").write_text(
        "-----BEGIN OPENSSH PRIVATE KEY-----\nfixture"
    )
    with pytest.raises(ValueError, match="credential|private"):
        snapshots.build(project, cfgs, inputs=["ordinary.txt"])


def test_partial_or_wrong_blob_cannot_be_published(tmp_path):
    body = b"abc"
    checksum = hashlib.sha256(body).hexdigest()
    for data in (b"ab", b"abd", b"abcd"):
        with pytest.raises(ValueError):
            snapshots.store_blob(tmp_path, checksum, len(body), io.BytesIO(data))
        assert not snapshots.has_blob(tmp_path, checksum, len(body))
    snapshots.store_blob(tmp_path, checksum, len(body), io.BytesIO(body))
    snapshots.store_blob(tmp_path, checksum, len(body), io.BytesIO(body))
    assert snapshots.has_blob(tmp_path, checksum, len(body))


@pytest.fixture
def remote_result(tmp_path):
    source = tmp_path / "source"
    configs = _design(source)
    host = tmp_path / "host"
    manifest = snapshots.build(source, configs)
    snapshot = snapshots.digest(manifest)
    for r in manifest["files"]:
        with (source / r["path"]).open("rb") as src:
            snapshots.store_blob(host, r["sha256"], r["size"], src)
    work = snapshots.materialize(host, manifest, snapshot)
    rid, batch = uuid.uuid4().hex, uuid.uuid4().hex
    execution.submit(
        host,
        configs,
        _remote=dict(
            source=work,
            manifest=manifest,
            batch_id=batch,
            run_ids=[rid],
            snapshot=snapshot,
            jobs=1,
        ),
    )
    execution.drain(host, batch_id=batch)
    run = execution.inspect_run(host, rid)
    assert [a["state"] for a in run["attempts"]] == ["FAILED", "SUCCEEDED"], run
    docs = []
    calls = []
    for a in run["attempts"]:
        a["admission"] = execution.attempt_binding(host, rid, a["number"])
        docs.append(evidence.describe(host, rid, a["number"], snapshot))

    def fetch(attempt, path, dest):
        calls.append((attempt, path))
        shutil.copyfile(execution._attempt_dir(host, rid, attempt) / path, dest)

    return (
        dict(
            run_id=rid,
            batch_id=batch,
            config=configs[0],
            snapshot=snapshot,
            run=run,
            descriptors=docs,
            fetch=fetch,
        ),
        calls,
        host,
    )


def test_selective_and_atomic_sync_and_full_reverification(tmp_path, remote_result):
    args, calls, host = remote_result
    local = tmp_path / "local"
    picked = evidence.sync(local, **args, selection=["checkpoints/seed.txt"])
    assert [Path(p).read_text() for p in picked["paths"]] == ["7", "7"]
    assert all(name != "metrics.jsonl" for _, name in calls)
    assert not execution._database(local).exists()

    bad = {**args, "fetch": lambda n, path, dest: dest.write_bytes(b"short transfer")}
    with pytest.raises(ValueError, match="mismatch"):
        evidence.sync(local, **bad)
    assert not execution._database(local).exists()
    with ThreadPoolExecutor(3) as pool:
        states = list(
            pool.map(lambda _: evidence.sync(local, **args)["state"], range(3))
        )
    assert states == ["SUCCEEDED"] * 3
    assert len(execution.list_runs(local)) == 1
    n_calls = len(calls)
    evidence.sync(local, **args)
    assert len(calls) == n_calls
    rid = args["run_id"]
    result = evidence.verify_import(local, rid)
    assert result["admissions"] == [d["admission"] for d in args["descriptors"]]
    final = execution._attempt_dir(local, rid, 2)
    assert (final / "artifacts/sum.txt").read_text() == str(7 * 8 * 15 // 6)
    assert (final / "verified.json").read_bytes() == (
        execution._attempt_dir(host, rid, 2) / "verified.json"
    ).read_bytes()
    failed = execution._attempt_dir(local, rid, 1)
    (failed / "stderr.log").write_bytes(b"damaged")
    with pytest.raises(ValueError, match="changed"):
        evidence.verify_import(local, rid)


def test_swapped_checkpoint_and_descriptor_rejected_before_publication(
    tmp_path, remote_result
):
    args, calls, host = remote_result
    local = tmp_path / "local"
    swapped = copy.deepcopy(args["descriptors"])
    swapped[0]["admission"] = swapped[1]["admission"]
    with pytest.raises(ValueError, match="attribution"):
        evidence.sync(local, **{**args, "descriptors": swapped})
    assert not calls

    # Transplant the registry of another correctly executed attempt of the same
    # run and seed. Update the transport checksum too: v2 ownership must catch it.
    target = next(
        f for f in args["descriptors"][0]["files"] if f["path"] == "outputs.json"
    )
    other = execution._attempt_dir(host, args["run_id"], 2) / "outputs.json"
    target.update(
        size=other.stat().st_size, sha256=hashlib.sha256(other.read_bytes()).hexdigest()
    )

    def wrong(attempt, name, dest):
        if attempt == 1 and name == "outputs.json":
            shutil.copyfile(other, dest)
        else:
            args["fetch"](attempt, name, dest)

    with pytest.raises(ValueError, match="owner"):
        evidence.sync(
            local, **{**args, "fetch": wrong}, selection=["checkpoints/seed.txt"]
        )
    assert not execution._database(local).exists()
    assert not (local / ".labkit/remote/selected").exists()


def test_restore_after_file_publish_before_sql_commit(
    tmp_path, remote_result, monkeypatch
):
    args, _, _ = remote_result
    local = tmp_path / "local"
    original = evidence._insert

    def interrupt(db, table, fields, row):
        path = db.execute("PRAGMA database_list").fetchone()[2]
        if table == "runs" and path == str(execution._database(local)):
            raise OSError("injected termination boundary")
        return original(db, table, fields, row)

    with monkeypatch.context() as m:
        m.setattr(evidence, "_insert", interrupt)
        with pytest.raises(OSError, match="termination"):
            evidence.sync(local, **args)
    assert execution.list_runs(local) == []
    assert execution._attempt_dir(local, args["run_id"], 2).is_dir()
    evidence.sync(local, **args)
    assert evidence.verify_import(local, args["run_id"])["verified"]


def test_cleanup_rechecks_complete_history_and_current_admissions(
    tmp_path, remote_result, monkeypatch
):
    from labkit import remote

    args, calls, host = remote_result
    local = tmp_path / "imported"
    evidence.sync(local, **args)
    rid = args["run_id"]
    # Isolated relative scratch is outside both the scientific receipt and the
    # promised cleanup verification. Collection preserves only registered data.
    for number in [1, 2]:
        (scratch,) = execution._attempt_dir(host, rid, number).rglob(
            "unregistered-scratch.dat"
        )
        assert scratch.read_text() == f"private scratch from attempt {number}"
    assert not list(local.rglob("unregistered-scratch.dat"))
    assert all("unregistered-scratch.dat" not in name for _, name in calls)
    monkeypatch.setattr(
        remote,
        "list_jobs",
        lambda _: [
            {"id": rid, "phase": "ACCEPTED", "sync": "VERIFIED", "instance_id": 51}
        ],
    )
    observed = {
        "remote_state": "SUCCEEDED",
        "snapshot": args["snapshot"],
        "remote_attempts": copy.deepcopy(args["run"]["attempts"]),
    }
    monkeypatch.setattr(remote, "status", lambda *_: observed)
    assert remote.pending_outputs(local, 51) == []
    observed["remote_attempts"].append(
        {**observed["remote_attempts"][-1], "admission": "f" * 64}
    )
    assert remote.pending_outputs(local, 51) == [rid]
    observed["remote_attempts"].pop()
    checkpoint = execution._attempt_dir(local, rid, 1) / "checkpoints/seed.txt"
    checkpoint.unlink()
    with pytest.raises(ValueError):
        remote.pending_outputs(local, 51)


def test_selective_get_cannot_read_other_researcher_files(
    tmp_path, remote_result, monkeypatch
):
    args, _, host = remote_result
    folder = execution._attempt_dir(host, args["run_id"], 2)
    (folder / "other.dat").write_text("private scratch")
    (folder / "metadata.json").write_text('{"added":"after success"}')
    data = (host, args["run_id"], 2, args["snapshot"])

    def expensive(*args):
        raise AssertionError("an individual get rehashed the whole attempt")

    from labkit import tracking

    monkeypatch.setattr(tracking, "verify_outputs", expensive)
    for name in ("other.dat", "artifacts/absent", "../outside", "metadata.json"):
        with pytest.raises(ValueError):
            evidence.open_evidence_file(*data, name)
    with evidence.open_evidence_file(*data, "checkpoints/seed.txt") as f:
        assert f.read() == b"7"


def test_repeated_full_sync_rechecks_imported_admission_rows(tmp_path, remote_result):
    args, _, _ = remote_result
    local = tmp_path / "imported"
    evidence.sync(local, **args)
    with execution._connection(local, write=True) as db:
        db.execute("UPDATE attempts SET worker_pid=worker_pid+1 WHERE number=1")
    with pytest.raises(ValueError, match="admission|history|previously|imported"):
        evidence.sync(local, **args)


def test_unquoted_configuration_credentials_are_rejected_before_blob_publication(
    tmp_path,
):
    project = tmp_path / "project"
    configs = _design(project)
    for name, value in [
        ("client.ini", "[account]\npassword = synthetic-placeholder\n"),
        ("settings.yaml", "oauth_token: synthetic-placeholder\n"),
        ("flow.yml", "service: {port: 42, api_key: synthetic-placeholder}\n"),
        ("research.conf", "AWS_SECRET_ACCESS_KEY=synthetic-placeholder\n"),
        ("research.properties", "api-key: synthetic-placeholder\n"),
    ]:
        body = value.encode()
        (project / name).write_bytes(body)
        with pytest.raises(ValueError, match="credential"):
            snapshots.build(project, configs, inputs=[name])
        assert not snapshots.blob_path(
            project / ".labkit/remote", hashlib.sha256(body).hexdigest()
        ).exists()
    (project / "settings.yaml").write_text(
        "token_count: 10\nlearning_rate: 0.005\nmax_tokens: 512\n"
    )
    assert snapshots.build(project, configs, files=["settings.yaml"])["files"]
