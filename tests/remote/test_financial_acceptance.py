"""Independent, offline failure cases for authorizing and reconciling paid leases."""

import json
import shutil
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

from labkit import config, remote, vast


class ProviderFixture:
    def __init__(self):
        self.instances_created = []
        self.after_read = None
        self.lock = threading.Lock()

    def account(self):
        return {"id": 11, "key_id": 12}

    def offers(self, **filters):
        return [
            dict(
                id=19,
                machine_id=29,
                gpu_name="Synthetic GPU",
                num_gpus=1,
                dph_total="1",
                inet_down_cost="0",
                inet_up_cost="0",
            )
        ]

    def instances(self, *, label=None, instance_id=None):
        with self.lock:
            selected = [
                r
                for r in self.instances_created
                if r["label"] == label or r["id"] == instance_id
            ]
        if self.after_read is not None and label is not None:
            self.after_read()
        return selected

    def _create(self, plan_id, terms):
        with self.lock:
            number = len(self.instances_created) + 1
            self.instances_created.append(
                dict(
                    id=number,
                    label="labkit-" + plan_id,
                    machine_id=29,
                    gpu_name="Synthetic GPU",
                    num_gpus=1,
                    actual_status="running",
                    intended_status="running",
                )
            )
            return number

    def _cleanup(self, instance_id, action):
        assert action == "destroy"
        with self.lock:
            self.instances_created[:] = [
                row for row in self.instances_created if row["id"] != instance_id
            ]


def prepare(project, api):
    return vast.plan(
        project,
        api,
        offer_id=19,
        disk_gb=8,
        image="synthetic",
        seconds=8,
        max_hourly_usd=1,
        max_total_usd=1,
        max_concurrent=1,
        download_gb=0,
        upload_gb=0,
    )["id"]


def authorize(project, api, plan):
    return vast.authorize(
        project,
        api,
        plan,
        authorize_charge=plan,
        authorize_deadline_stop=True,
        start_watcher=lambda *_: None,
    )


def test_restored_financial_plan_cannot_duplicate_provider_create(tmp_path):
    primary = tmp_path / "primary"
    primary.mkdir()
    api = ProviderFixture()
    plan = prepare(primary, api)
    backup = tmp_path / "backup"
    shutil.copytree(primary, backup)
    barrier = threading.Barrier(2)

    def after_read():
        try:
            barrier.wait(timeout=0.5)
        except threading.BrokenBarrierError:
            pass  # The corrected implementation rejects the copy before it gets here.

    api.after_read = after_read

    def issue(project):
        try:
            return authorize(project, api, plan)["state"]
        except ValueError:
            return "REJECTED"

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(issue, [primary, backup]))
    assert results == ["ACTIVE", "REJECTED"]
    assert len(api.instances_created) == 1


def test_matching_label_without_paid_admission_cannot_become_deadline_free_lease(
    tmp_path,
):
    project = tmp_path / "project"
    project.mkdir()
    api = ProviderFixture()
    plan = prepare(project, api)
    # Represent a label collision while the plan was still inert. A unique provider
    # label can also come from a restored, separately dispatched project.
    api._create(plan, {})
    try:
        authorize(project, api, plan)
    except ValueError:
        pass
    assert len(api.instances_created) == 1
    try:
        vast.reconcile(project, api, plan, adopt=1, enforce_deadline=True)
    except ValueError:
        pass
    (lease,) = vast.lease_records(project)
    assert lease["state"] != "ACTIVE" or lease["deadline"] is not None


def test_rejected_redirect_to_managed_rental_does_not_block_its_cleanup(tmp_path):
    """A rejected plan targeting a paid lease cannot leave undeliverable output claims."""
    api = ProviderFixture()
    lease = prepare(tmp_path, api)
    instance = authorize(tmp_path, api, lease)["instance_id"]
    locator = {"backend": "vast", "root": "/research", "python": "/venv/bin/python"}
    endpoints = {
        name: {
            **locator,
            "host": name,
            "instance_id": num,
            "authorize_existing_instance": num,
        }
        for name, num in [("existing", 81), ("managed", instance)]
    }
    (tmp_path / "labkit.profiles.json").write_text(json.dumps(endpoints))
    (tmp_path / "count.py").write_text("print(6 * 7)\n")
    runs = list(
        config.plan(
            {"name": "count", "entrypoint": "count.py", "seeds": [13]}, tmp_path
        ).runs()
    )
    batch = uuid.uuid4().hex
    remote.prepare(
        tmp_path, runs, backend="vast", name="existing", jobs=1, submission_id=batch
    )
    with pytest.raises(ValueError, match="different|belongs|destination"):
        remote.prepare(
            tmp_path, runs, backend="vast", name="managed", jobs=1, submission_id=batch
        )
    assert [job["instance_id"] for job in remote.list_jobs(tmp_path, batch)] == [81]
    removed = vast.cleanup(
        tmp_path,
        api,
        lease,
        "destroy",
        confirm_instance=instance,
        outputs_reviewed=True,
    )
    assert removed["state"] == "DESTROYED"
