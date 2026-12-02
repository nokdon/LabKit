"""One real CPU batch, a disposable directory Volume, and zero billed SDK calls."""

import json
import shutil
import sys
import time
from types import SimpleNamespace

import pytest

from labkit import (
    config,
    execution,
    modal_backend,
    modal_control,
    modal_runner,
    modal_sdk,
    remote,
    remote_evidence,
    snapshots,
)


def profile():
    return {
        "backend": "modal",
        "environment": "lab",
        "app_name": "test-app",
        "app_id": "ap-Kit",
        "image_id": "im-Kit",
        "volume_name": "test-data",
        "volume_id": "vo-Kit",
        "gpu": None,
        "cpu": 1,
        "memory_mib": 1024,
        "timeout": 120,
        "budget": {
            "cpu_core_hour_usd": "0.1",
            "memory_gib_hour_usd": "0.01",
            "gpu_hour_usd": 0,
            "storage_gib_month_usd": "0.01",
            "egress_gib_usd": "0.01",
            "estimated_retained_gib": 1,
            "estimated_egress_gib": 1,
            "retention_days": 2,
            "reserve_usd": "0.2",
            "max_hourly_usd": 1,
            "max_total_usd": 1,
            "max_concurrent": 1,
            "quoted_at": int(time.time()),
        },
    }


class VolumeDouble:
    def __init__(self, path):
        self.volume = path
        self.volume.mkdir()
        self.creates = 0
        self.uploads = 0
        self.tags = {}
        self.exit_code = None
        self.uncertain = False

    def upload(self, project, plan):
        self.uploads += 1
        self.plan = plan
        prefix = self.volume / "labkit" / plan["batch_id"]
        blobs = prefix / "inputs"
        blobs.mkdir(parents=True)
        for f in plan["manifest"]["files"]:
            shutil.copyfile(
                snapshots.blob_path(project / ".labkit/remote", f["sha256"]),
                blobs / f["sha256"],
            )
        (prefix / "plan.json").write_bytes(snapshots.canonical(plan))

    def create(self, plan, seconds, tags):
        self.creates += 1
        self.tags = tags
        assert seconds <= plan["timeout"]
        if self.uncertain:
            raise TimeoutError("dropped create response")
        return "sb-Test"

    def run(self):
        plan = self.plan
        self.exit_code = modal_runner.run(
            self.volume,
            plan["batch_id"],
            scratch=self.volume.parent / "work",
            plan_sha256=snapshots.digest(plan),
            commit=lambda: None,
        )

    def candidates(self, tags):
        return ["sb-Test"] if self.tags == tags else []

    def observe(self, sandbox_id, tags):
        assert self.tags == tags and sandbox_id == "sb-Test"
        return self.exit_code

    def read(self, name):
        with (self.volume / name).open("rb") as stream:
            while data := stream.read(777):
                yield data

    def terminate(self, sandbox_id):
        assert sandbox_id == "sb-Test"
        self.exit_code = 143


@pytest.fixture
def study(tmp_path):
    project = tmp_path / "laptop"
    project.mkdir()
    (project / "labkit.profiles.json").write_text(json.dumps({"gpu": profile()}))
    (project / "sum.py").write_text(
        "from labkit import Experiment\nwith Experiment.from_environment() as e:\n"
        "    n=e.seed\n    v=sum(k*k for k in range(n+1))\n    print(v)\n"
        "    e.log(metrics={'moment':v})\n    e.save_checkpoint('seed.txt',str(n))\n"
        "    e.save_artifact('moment.txt',str(v))\n"
    )
    runs = list(
        config.plan(
            {"name": "moment", "entrypoint": "sum.py", "seeds": [3, 11]}, project
        ).runs()
    )
    return project, runs, VolumeDouble(tmp_path / "volume")


def test_offline_preview_complete_import_and_retained_storage_release(
    study, monkeypatch
):
    project, runs, api = study

    def forbidden(*args, **kwargs):
        raise AssertionError("an inert plan contacted the provider")

    monkeypatch.setattr(modal_control, "provider", forbidden)
    preview = modal_backend.prepare(project, runs, name="gpu", jobs=2, dry_run=True)
    assert preview["planned"] == 2
    assert not (project / ".labkit").exists()
    planned = modal_backend.prepare(project, runs, name="gpu", jobs=2)
    batch = planned["batch_id"]
    assert modal_control.authorize(project, batch)["state"] == "PLANNED"
    with pytest.raises(ValueError):
        modal_control.authorize(project, batch, confirm=batch)
    monkeypatch.setattr(modal_control, "provider", lambda _, **kwargs: api)
    assert (
        modal_control.authorize(project, batch, confirm=batch, retain=True)[
            "sandbox_id"
        ]
        == "sb-Test"
    )
    with pytest.raises(FileNotFoundError, match="no published outcome"):
        remote.status(project, planned["run_ids"][0])
    assert remote.list_jobs(project, batch)[0]["connection"] == "AWAITING_PUBLICATION"
    monkeypatch.setenv("MODAL_SANDBOX_ID", "sb-Test")
    monkeypatch.setenv("MODAL_IMAGE_ID", "im-Kit")
    api.run()  # Native scientific process and verified original receipts; SDK transport doubled.
    assert modal_control.reconcile(project, batch)["state"] == "TERMINATED"
    with pytest.raises(ValueError):
        modal_control.release(project, batch, batch)
    for n, rid in zip([3, 11], planned["run_ids"], strict=True):
        assert (
            remote.sync(project, rid, selection=["checkpoints/seed.txt"])["scope"]
            == "selected"
        )
        assert remote.sync(project, rid)["state"] == "SUCCEEDED"
        assert (
            remote_evidence.verify_import(project, rid)["snapshot"]
            == planned["snapshot"]
        )
        result = execution._attempt_dir(project, rid, 1) / "artifacts/moment.txt"
        assert int(result.read_text()) == n * (n + 1) * (2 * n + 1) // 6
    assert modal_control.release(project, batch, batch)["state"] == "RELEASED"
    assert (api.volume / "labkit" / batch / "plan.json").exists()


def test_ambiguous_create_not_repeated_and_explicit_reconciliation(study, monkeypatch):
    project, runs, api = study
    monkeypatch.setattr(modal_control, "provider", lambda _, **kwargs: api)
    batch = modal_backend.prepare(project, runs, name="gpu")["batch_id"]
    api.uncertain = True
    with pytest.raises(ValueError, match="uncertain"):
        modal_control.authorize(project, batch, confirm=batch, retain=True)
    with pytest.raises(ValueError, match="consumed"):
        modal_control.authorize(project, batch, confirm=batch, retain=True)
    with pytest.raises(ValueError):
        modal_control.reconcile(project, batch, provider_id="sb-Other")
    assert (
        modal_control.reconcile(project, batch, provider_id="sb-Test")["state"]
        == "RUNNING"
    )
    assert api.creates == api.uploads == 1
    with pytest.raises(ValueError):
        modal_control.cancel(project, batch, "wrong")
    assert modal_control.cancel(project, batch, batch)["state"] == "TERMINATED"
    with pytest.raises((ValueError, FileNotFoundError)):
        remote.sync(project, remote.list_jobs(project, batch)[0]["id"])

    with pytest.raises(ValueError):
        modal_control.release(project, batch, batch)
    result = modal_control.release(project, batch, batch, accept_incomplete=batch)
    assert result["state"] == "RELEASED" and "incomplete" in result["note"]
    assert remote.list_jobs(project, batch)[0]["sync"] != "VERIFIED"


def test_native_adapter_rejects_replaced_volume_before_any_compute(monkeypatch):
    p = profile()
    calls = []

    def app_lookup(name, **kwargs):
        calls.append(("app", name, kwargs))
        return SimpleNamespace(app_id=p["app_id"])

    def volume_lookup(name, **kwargs):
        calls.append(("volume", name, kwargs))
        return SimpleNamespace(hydrate=lambda: SimpleNamespace(object_id="vo-Replaced"))

    fake = SimpleNamespace(
        App=SimpleNamespace(lookup=app_lookup),
        Volume=SimpleNamespace(from_name=volume_lookup),
    )
    monkeypatch.setitem(sys.modules, "modal", fake)
    monkeypatch.setattr(modal_sdk, "version", lambda _: "1.7.0")
    with pytest.raises(ValueError, match="identity"):
        modal_sdk.Provider(p)
    assert all(c[2]["create_if_missing"] is False for c in calls)
    assert calls[0][1] == p["app_name"] and calls[1][2]["version"] == 2


def test_archive_and_lifecycle_survive_retirement_of_compute_image_and_app(monkeypatch):
    p = profile()
    volume = SimpleNamespace(
        object_id=p["volume_id"], read_file=lambda _: iter([b"surviving bytes"])
    )
    tags = {"labkit_plan": "fixture"}
    sandbox = SimpleNamespace(
        object_id="sb-Control", get_tags=lambda: tags, poll=lambda: 0
    )
    # No App or Image namespace is available. These read paths have their own
    # minimal dependencies after a publisher/deployment has been retired.
    sdk = SimpleNamespace(
        Volume=SimpleNamespace(
            from_name=lambda *a, **kw: SimpleNamespace(hydrate=lambda: volume)
        ),
        Sandbox=SimpleNamespace(from_id=lambda sid: sandbox),
    )
    monkeypatch.setitem(sys.modules, "modal", sdk)
    monkeypatch.setattr(modal_sdk, "version", lambda _: "1.7.0")
    assert (
        b"".join(modal_sdk.Provider(p, purpose="archive").read("labkit/result"))
        == b"surviving bytes"
    )
    assert modal_sdk.Provider(p, purpose="lifecycle").observe("sb-Control", tags) == 0
