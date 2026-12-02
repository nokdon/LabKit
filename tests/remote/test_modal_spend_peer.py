"""Independent, offline authorization checks across two different provider types."""

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from decimal import localcontext

import pytest

from labkit import config, modal_backend, modal_control, remote
from .test_financial_acceptance import (
    ProviderFixture,
    prepare as vast_plan,
    authorize as vast_buy,
)


def profile():
    return {
        "backend": "modal",
        "environment": "science",
        "app_id": "ap-Test123",
        "app_name": "test-app",
        "image_id": "im-Test123",
        "volume_id": "vo-Test123",
        "volume_name": "evidence",
        "gpu": None,
        "cpu": 1,
        "memory_mib": 1024,
        "timeout": 300,
        "budget": {
            "gpu_hour_usd": "0",
            "cpu_core_hour_usd": "1.01",
            "memory_gib_hour_usd": "0.01",
            "egress_gib_usd": "0.02",
            "storage_gib_month_usd": "0.10",
            "estimated_retained_gib": 1,
            "estimated_egress_gib": 1,
            "retention_days": 10,
            "reserve_usd": 0,
            "max_total_usd": 5,
            "max_hourly_usd": 2,
            "max_concurrent": 1,
            "quoted_at": int(time.time()),
        },
    }


def test_modal_quote_ignores_callers_decimal_rounding():
    p = profile()
    # Authorized hourly cap 1.01, actual hourly price 1.02.
    p["budget"]["max_hourly_usd"] = "1.01"
    with localcontext() as ctx, pytest.raises(ValueError, match="exceeds"):
        ctx.prec = 2
        modal_backend.quote(p)


def test_one_spending_slot_is_shared_by_vast_and_modal(tmp_path, monkeypatch):
    (tmp_path / "calc.py").write_text("print(2+2)\n")
    (tmp_path / "labkit.profiles.json").write_text(json.dumps({"m": profile()}))
    runs = config.plan(
        {"name": "pairs", "entrypoint": "calc.py", "seeds": [2, 7]}, tmp_path
    ).runs()
    batch = remote.prepare(tmp_path, runs, backend="modal", name="m", jobs=2)[
        "batch_id"
    ]
    vast = ProviderFixture()
    lease = vast_plan(tmp_path, vast)
    created = []

    class Sandbox:
        def upload(self, *args):
            pass

        def create(self, *args):
            created.append("sb-History1")
            return created[-1]

    monkeypatch.setattr(modal_control, "provider", lambda _, **kwargs: Sandbox())
    start = threading.Barrier(2)

    def authorize(operation):
        start.wait(timeout=10)
        try:
            return operation()["state"]
        except ValueError as exc:
            assert (
                "concurrent" in str(exc)
                or "outstanding" in str(exc)
                or "unresolved" in str(exc)
            )
            return "BLOCKED"

    with ThreadPoolExecutor(2) as pool:
        states = list(
            pool.map(
                authorize,
                [
                    lambda: modal_control.authorize(
                        tmp_path, batch, confirm=batch, retain=True
                    ),
                    lambda: vast_buy(tmp_path, vast, lease),
                ],
            )
        )
    assert states.count("BLOCKED") == 1
    assert len(vast.instances_created) + len(created) == 1


@pytest.mark.parametrize("delivery", ["upload-only", "wrong-sandbox"])
def test_unrelated_modal_volume_archive_cannot_satisfy_paid_run(
    tmp_path, monkeypatch, delivery
):
    import shutil
    from labkit import execution, modal_runner, snapshots

    project = tmp_path / "laptop"
    project.mkdir()
    p = profile()
    (project / "labkit.profiles.json").write_text(json.dumps({"m": p}))
    (project / "calc.py").write_text(
        "from labkit import Experiment\nwith Experiment.from_environment() as e: e.log(metrics={'sum':sum(range(e.seed))})\n"
    )
    runs = config.plan(
        {
            "name": "triangular",
            "entrypoint": "calc.py",
            "seeds": [7],
            "metrics": ["sum"],
        },
        project,
    ).runs()
    staged = remote.prepare(project, runs, backend="modal", name="m", jobs=1)
    batch = staged["batch_id"]
    rid = staged["run_ids"][0]
    plan = modal_backend.plan_from(remote._batch(project, batch))
    volume = tmp_path / "volume"
    prefix = volume / "labkit" / batch
    (prefix / "inputs").mkdir(parents=True)
    (prefix / "plan.json").write_bytes(snapshots.canonical(plan))
    for f in plan["manifest"]["files"]:
        shutil.copyfile(
            snapshots.blob_path(project / ".labkit/remote", f["sha256"]),
            prefix / "inputs" / f["sha256"],
        )
    monkeypatch.setenv("MODAL_SANDBOX_ID", "sb-DifferentWorker")
    monkeypatch.setenv("MODAL_IMAGE_ID", p["image_id"])
    assert (
        modal_runner.run(
            volume,
            batch,
            scratch=tmp_path / "older-worker",
            plan_sha256=snapshots.digest(plan),
            commit=lambda: None,
        )
        == 0
    )

    class Provider:
        def upload(self, *args):
            if delivery == "upload-only":
                raise OSError("old files at destination")

        def create(self, *args):
            return "sb-ExpectedWorker"

        def read(self, path):
            yield (volume / path).read_bytes()

    monkeypatch.setattr(modal_control, "provider", lambda _, **kwargs: Provider())
    if delivery == "upload-only":
        with pytest.raises(ValueError):
            modal_control.authorize(project, batch, confirm=batch, retain=True)
    else:
        modal_control.authorize(project, batch, confirm=batch, retain=True)
    with pytest.raises(ValueError):
        remote.sync(project, rid)
    assert execution.list_runs(project, batch) == []
