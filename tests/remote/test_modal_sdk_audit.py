"""Independent offline SDK and ambiguous charge tests; no provider credentials are used."""

import json
import sys
from types import SimpleNamespace

import pytest

from labkit import config, modal_control, modal_sdk, remote
from .test_modal_spend_peer import profile


def prepare(project):
    p = profile()
    (project / "labkit.profiles.json").write_text(json.dumps({"batch": p}))
    (project / "run.py").write_text("print(sum(range(4)))\n")
    runs = config.plan(
        {"name": "sum", "entrypoint": "run.py", "seeds": [3]}, project
    ).runs()
    return remote.prepare(project, runs, backend="modal", name="batch", jobs=1)[
        "batch_id"
    ]


def test_missing_image_rejected_before_billable_data_transfer(tmp_path, monkeypatch):
    p = profile()
    batch = prepare(tmp_path)
    store = []
    app = SimpleNamespace(app_id=p["app_id"])

    class Volume:
        object_id = p["volume_id"]

        def hydrate(self):
            return self

        def batch_upload(self, **kwargs):
            store.append("provider upload")
            raise AssertionError("storage operation on invalid image")

    class MissingImage:
        # The real SDK returns the input ID without contacting its backend here.
        object_id = p["image_id"]

        def build(self, app):
            assert app.app_id == p["app_id"]
            raise LookupError("no such image")

    module = SimpleNamespace(
        App=SimpleNamespace(lookup=lambda *args, **kwargs: app),
        Volume=SimpleNamespace(from_name=lambda *args, **kwargs: Volume()),
        Image=SimpleNamespace(from_id=lambda *args, **kwargs: MissingImage()),
    )
    monkeypatch.setitem(sys.modules, "modal", module)
    monkeypatch.setattr(modal_sdk, "version", lambda name: "1.7.0")
    with pytest.raises(ValueError):
        modal_control.authorize(tmp_path, batch, confirm=batch, retain=True)
    assert not store, "attempted billable upload before checking existing image"
    assert modal_control.lease_records(tmp_path)[0]["state"] == "PLANNED"


def test_completed_sandbox_can_be_reconciled_after_lost_create_reply(
    tmp_path, monkeypatch
):
    batch = prepare(tmp_path)
    sid = "sb-TestFast123"

    class FastSandbox:
        calls = 0
        tags = None

        def upload(self, *args):
            pass

        def create(self, plan, seconds, tags):
            self.calls += 1
            self.tags = tags
            raise TimeoutError("create acknowledgement lost, sandbox has finished")

        def candidates(self, tags):
            return []  # SDK 1.7.0 Sandbox.list filters include_finished=False.

        def observe(self, lookup, tags):
            if lookup != sid or tags != self.tags:
                raise LookupError("no such completed Sandbox")
            return 0

    api = FastSandbox()
    monkeypatch.setattr(modal_control, "provider", lambda p, **kwargs: api)
    with pytest.raises(ValueError, match="uncertain"):
        modal_control.authorize(tmp_path, batch, confirm=batch, retain=True)
    with pytest.raises(ValueError):
        modal_control.reconcile(tmp_path, batch, provider_id="sb-Other")
    assert modal_control.lease_records(tmp_path)[0]["sandbox_id"] is None
    result = modal_control.reconcile(tmp_path, batch, provider_id=sid)
    assert (
        result["state"] == "TERMINATED"
        and result["sandbox_id"] == sid
        and api.calls == 1
    )


def test_uncertain_termination_only_retries_after_explicit_fresh_ownership(
    tmp_path, monkeypatch
):
    batch = prepare(tmp_path)
    sid = "sb-TestActive123"

    class Running:
        stopped = False
        tag_mismatch = False
        mutations = 0

        def upload(self, *args):
            pass

        def create(self, plan, seconds, tags):
            self.expected = tags
            return sid

        def observe(self, lookup, tags):
            if self.tag_mismatch or lookup != sid or tags != self.expected:
                raise ValueError("different provider identity")
            return 137 if self.stopped else None

        def terminate(self, lookup):
            self.mutations += 1
            assert lookup == sid
            if self.mutations == 1:
                raise TimeoutError(
                    "no acknowledgement, mutation did not reach provider"
                )
            self.stopped = True

    api = Running()
    monkeypatch.setattr(modal_control, "provider", lambda p, **kwargs: api)
    modal_control.authorize(tmp_path, batch, confirm=batch, retain=True)
    with pytest.raises(ValueError):
        modal_control.cancel(tmp_path, batch, batch)
    assert modal_control.reconcile(tmp_path, batch)["state"] == "STOPPING"
    assert modal_control.cancel(tmp_path, batch, batch)["state"] == "STOPPING"
    api.tag_mismatch = True
    with pytest.raises(ValueError):
        modal_control.cancel(tmp_path, batch, batch, retry_unconfirmed=True)
    assert api.mutations == 1
    api.tag_mismatch = False
    assert (
        modal_control.cancel(tmp_path, batch, batch, retry_unconfirmed=True)["state"]
        == "TERMINATED"
    )
    assert api.mutations == 2
