import concurrent.futures
import json
import os
import subprocess

import pytest

from labkit import Experiment, tracking


@pytest.fixture
def attempt(tmp_path, monkeypatch):
    folder = tmp_path / "attempt"
    folder.mkdir()
    config = {
        "parameters": {"x": 1},
        "seed": 45,
        "metrics": ["x", "y"],
        "artifacts": ["data.txt"],
    }
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config))
    for key, val in dict(
        CONFIG=path, ATTEMPT_DIR=folder, RUN_ID="r1", RESOURCES='{"gpus":0}'
    ).items():
        monkeypatch.setenv("LABKIT_" + key, str(val))
    monkeypatch.delenv("LABKIT_RESUME", raising=False)
    return folder, config


def test_environment_api_and_output_receipt(attempt):
    folder, config = attempt
    with Experiment.from_environment() as exp:
        assert (exp.config["x"], exp.seed, exp.resources["gpus"], exp.resume_path) == (
            1,
            45,
            0,
            None,
        )
        exp.log(step=0, metrics={"x": 3})
        exp.log(metrics={"x": 8, "y": 2})
        exp.status("computing")
        exp.set_metadata({"unit": "s"})
        exp.set_metadata({"batch": 2})
        saved = exp.save_artifact("data.txt", "hello")
        with pytest.raises(FileExistsError):
            exp.save_artifact("data.txt", "replace")
        checkpoint = exp.register_checkpoint("state.bin", saved)
    assert json.loads((folder / "progress.json").read_text()) == {
        "message": "computing"
    }
    assert json.loads((folder / "metadata.json").read_text()) == {
        "unit": "s",
        "batch": 2,
    }
    assert [r["step"] for r in tracking.read_metrics(folder)] == [0, 1]
    assert tracking.checkpoint_path(folder, "state.bin") == checkpoint
    tracking.finalize_outputs(folder, config)
    tracking.verify_outputs(folder, config)
    with pytest.raises(ValueError, match="verified"):
        Experiment.from_environment().save_artifact("bad.txt", "later")
    checkpoint.chmod(0o600)
    checkpoint.write_bytes(b"HELLO")
    with pytest.raises(ValueError, match="checksum"):
        tracking.checkpoint_path(folder, "state.bin")
    with pytest.raises(ValueError, match="checksum"):
        tracking.verify_outputs(folder, config)


def test_partial_or_malformed_metrics_fail(attempt):
    folder, _ = attempt
    p = folder / "metrics.jsonl"
    p.write_bytes(b'{"step":0,"metrics":{"x":2}}\n{"s')
    assert len(list(tracking.read_metrics(folder, live=True))) == 1
    with pytest.raises(ValueError, match="incomplete metric row"):
        tracking.finalize_outputs(folder, {})
    for malformed in (
        b'{"step":0,"metrics":{"x":2,"x":1}}',
        b'{"step":0,"metrics":{"x":NaN}}',
        b'{"step":false,"metrics":{"x":2}}',
        b'{"step":0,"metrics":{}}',
        b'{"step":0,"metrics":{"x":1e9999}}',
    ):
        p.write_bytes(malformed + b"\n")
        with pytest.raises(ValueError, match="line 1"):
            list(tracking.read_metrics(folder))


def test_changed_valid_metrics_reported(attempt):
    folder, _ = attempt
    with Experiment.from_environment() as exp:
        exp.log(metrics={"x": 9})
    tracking.finalize_outputs(folder, {"metrics": ["x"]})
    (folder / "metrics.jsonl").write_text('{"step":0,"metrics":{"x":1}}\n')
    with pytest.raises(ValueError, match="checksum"):
        list(tracking.read_metrics(folder))


def test_required_and_missing_outputs(attempt):
    folder, config = attempt
    with pytest.raises(ValueError, match="missing declared artifacts"):
        tracking.finalize_outputs(folder, config)
    with Experiment.from_environment() as exp:
        dest = exp.save_artifact("data.txt", b"01234")
    with pytest.raises(ValueError, match="missing declared metrics"):
        tracking.finalize_outputs(folder, config)
    dest.unlink()
    with pytest.raises(ValueError, match="registered output is missing"):
        tracking.finalize_outputs(folder, config)
    with pytest.raises(FileNotFoundError):
        tracking.checkpoint_path(folder, "never")


@pytest.mark.parametrize(
    "name", ["../me", "/tmp/file", "a/../pass", ".env", "\\x", "x//file", "x\ny"]
)
def test_unsafe_names(attempt, name):
    with Experiment.from_environment() as exp, pytest.raises(ValueError):
        exp.save_artifact(name, b"secret")


def test_symlink_fifo_and_unregistered_entries(attempt, tmp_path):
    folder, _ = attempt
    (folder / "artifacts").symlink_to(tmp_path, target_is_directory=True)
    with Experiment.from_environment() as exp, pytest.raises(ValueError):
        exp.save_artifact("outside", b"x")
    assert not (tmp_path / "outside").exists()
    (folder / "artifacts").unlink()
    (folder / "artifacts").mkdir()
    (folder / "artifacts" / "orphan").write_bytes(b"orphan")
    with pytest.raises(ValueError, match="unregistered"):
        tracking.finalize_outputs(folder, {})
    os.mkfifo(folder / "metrics.jsonl")
    with pytest.raises(ValueError, match="regular"):
        list(tracking.read_metrics(folder))


def test_sdk_invalid_values_and_consistent_steps(attempt):
    with Experiment.from_environment() as exp:
        exp.log(step=0, metrics={"x": 1})
        exp.log(step=0, metrics={"y": 2})
        for item in (True, None, float("inf"), float("nan"), "12", [1]):
            with pytest.raises(ValueError):
                exp.log(metrics={"x": item})
        with pytest.raises(ValueError, match="must increase"):
            exp.log(step=0, metrics={"x": 2})
        with pytest.raises(ValueError, match="undeclared"):
            exp.log(metrics={"z": 2})
        with Experiment.from_environment() as other, pytest.raises(BlockingIOError):
            other.log(metrics={"x": 2})
    with Experiment.from_environment() as reopened:
        reopened.log(metrics={"y": 3})
    assert list(tracking.read_metrics(attempt[0]))[-1]["step"] == 1


def test_numpy_and_concurrent_registration(attempt):
    np = pytest.importorskip("numpy")
    with Experiment.from_environment() as exp:
        data = np.array([3, 5], dtype=np.float64)
        dest = exp.save_artifact("a.npy", data)
        np.testing.assert_array_equal(np.load(dest, allow_pickle=False), data)
        with pytest.raises(ValueError):
            exp.save_artifact("object.npy", np.array([{}], dtype=object))
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda i: exp.save_artifact(str(i), str(i)), range(12)))
            list(pool.map(lambda i: exp.log(metrics={"x": i}), range(12)))
    assert len(tracking.inventory(attempt[0])) == 13
    assert len(list(tracking.read_metrics(attempt[0]))) == 12


def test_prevent_ancestor_git_capture(tmp_path, monkeypatch):
    ancestor = tmp_path / "ancestor"
    child = ancestor / "child"
    child.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(ancestor)], check=True)
    (ancestor / "passwords.txt").write_text("private")
    (child / "algo.py").write_text("x = 0\n")
    (child / "helper.py").write_text("x = 42\n")
    monkeypatch.setenv("PRIVATE_TOKEN", "exclude_value")
    meta = tracking.capture_environment(
        child, {"entrypoint": "algo.py", "source_files": ["helper.py"]}, {}
    )
    assert not meta["git"]["available"]
    assert meta["source"]["files"]["helper.py"]["utf8"] == "x = 42\n"
    dumped = json.dumps(meta)
    assert (
        "passwords.txt" not in dumped
        and "exclude_value" not in dumped
        and "x = 0" not in dumped
    )
    assert meta["dependencies"] and meta["hardware"]["affinity_cpus"] > 0
    (child / "helper.py").unlink()
    (child / "helper.py").symlink_to(ancestor / "passwords.txt")
    with pytest.raises(ValueError, match="symlink"):
        tracking.capture_environment(
            child, {"entrypoint": "algo.py", "source_files": ["helper.py"]}, {}
        )


def test_project_git_status_and_source_changes(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "track.py").write_text("x=3\n")
    subprocess.run(["git", "-C", str(tmp_path), "add", "track.py"], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(tmp_path),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=t@localhost",
            "commit",
            "-qm",
            "base",
        ],
        check=True,
    )
    config = {"entrypoint": "track.py"}
    first = tracking.capture_environment(tmp_path, config, {})
    assert first["git"]["commit"] and not first["git"]["dirty"]
    (tmp_path / "track.py").write_text("x=4\n")
    second = tracking.capture_environment(tmp_path, config, {})
    delta = tracking.environment_diff(first, second)
    assert delta["/git/dirty"] == {"left": False, "right": True}
    assert delta["/source/sha256"]["left"] != delta["/source/sha256"]["right"]
    assert tracking.environment_diff({"a/b": None}, {}) == {"/a~1b": {"left": None}}


def test_receipt_spots_valid_edit_to_environment_and_malformed_receipt(attempt):
    folder, _ = attempt
    path = folder / "environment.json"
    tracking.write_json(path, {"python": "3.13"})
    tracking.finalize_outputs(folder, {})
    assert tracking.read_environment(folder, verified=True)["python"] == "3.13"
    tracking.write_json(path, {"python": "3.10"})
    with pytest.raises(ValueError, match="checksum"):
        tracking.read_environment(folder, verified=True)
    (folder / "verified.json").write_text("null")
    with pytest.raises(ValueError, match="malformed integrity receipt"):
        list(tracking.read_metrics(folder))


def test_corrupt_custom_metadata_prevents_success(attempt):
    folder, _ = attempt
    (folder / "metadata.json").write_bytes(b"null")
    with pytest.raises(ValueError, match="metadata.json"):
        tracking.finalize_outputs(folder, {})


def test_missing_receipt_never_rewritten_by_historical_verification(attempt):
    folder, _ = attempt
    tracking.finalize_outputs(folder, {})
    (folder / "verified.json").unlink()
    with pytest.raises(ValueError, match="missing integrity receipt"):
        tracking.verify_outputs(folder, {})
    assert not (folder / "verified.json").exists()


def test_environment_diff_preserves_types_in_arrays():
    assert tracking.environment_diff({"x": [True]}, {"x": [1]}) == {
        "/x": {"left": [True], "right": [1]}
    }
