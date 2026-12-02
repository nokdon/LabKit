"""Real OpenSSH data plane and an offline, dedicated-rental provider fixture."""

import json
from pathlib import Path
import time

import pytest

from labkit import backends, config, execution, remote, remote_evidence, vast
from .loopback import loopback
from .test_financial_acceptance import ProviderFixture, authorize
from .test_ssh_host import _remote_python


class Rental(ProviderFixture):
    def __init__(self):
        super().__init__()
        self.port = None
        self.destroyed = []

    def instance(self, instance_id):
        (row,) = self.instances(instance_id=instance_id)
        return {**row, "ssh_host": "127.0.0.1", "ssh_port": self.port}

    def _cleanup(self, instance_id, action):
        assert action == "destroy" and self.instances_owned(instance_id)
        self.destroyed.append(instance_id)
        self.instances_created.clear()

    def instances_owned(self, instance_id):
        return len(self.instances(instance_id=instance_id)) == 1


def test_owned_vast_route_checks_provider_identity_and_preserves_scientific_evidence(
    tmp_path, monkeypatch
):
    project = tmp_path / "project"
    project.mkdir()
    api = Rental()
    plan = vast.plan(
        project,
        api,
        offer_id=19,
        disk_gb=8,
        image="synthetic",
        seconds=180,
        max_hourly_usd=1,
        max_total_usd=1,
        max_concurrent=1,
        download_gb=0,
        upload_gb=0,
    )
    lease = authorize(project, api, plan["id"])
    iid = lease["instance_id"]
    monkeypatch.setattr(vast, "VastAPI", lambda: api)
    with loopback(tmp_path / "sshd", _remote_python()) as server:
        profile = {
            **server.profile,
            "backend": "vast",
            "instance_id": iid,
            "authorize_existing_instance": iid,
        }
        (project / "labkit.profiles.json").write_text(json.dumps({"pair": profile}))
        (project / "moment.py").write_text(
            "from labkit import Experiment\n"
            "with Experiment.from_environment() as e:\n"
            "    result=sum(i*i for i in range(e.seed))\n"
            '    e.log(metrics={"moment":result})\n'
            '    e.save_checkpoint("seed.txt",str(e.seed))\n'
            '    e.save_artifact("sum.txt",str(result))\n'
        )
        spec = config.plan(
            {
                "name": "sum",
                "entrypoint": "moment.py",
                "seeds": [6],
                "metrics": ["moment"],
                "checkpoints": ["seed.txt"],
                "artifacts": ["sum.txt"],
            },
            project,
        )
        backend = backends.executor(project, "vast", "pair")
        staged = backend.submit(spec.runs(), enqueue=True)
        batch, rid = staged["batch_id"], staged["run_ids"][0]
        api.port = server.port + 1
        with pytest.raises(ValueError, match="endpoint"):
            remote.send(project, batch)
        assert not Path(profile["root"]).exists()
        assert not api.destroyed
        api.port = server.port
        assert remote.send(project, batch)["phase"] == "ACCEPTED"
        until = time.monotonic() + 30
        while time.monotonic() < until:
            seen = backend.status(rid)
            if seen["state"] == "AWAITING_SYNC":
                break
            time.sleep(0.1)
        assert (
            seen["state"] == "AWAITING_SYNC"
            and seen["instance_id"] == iid
            and seen["backend"] == "vast"
        )
        assert (
            seen["snapshot"] == staged["snapshot"] and len(seen["remote_attempts"]) == 1
        )
        with pytest.raises(ValueError, match="pending"):
            vast.cleanup(
                project,
                api,
                plan["id"],
                "destroy",
                confirm_instance=iid,
                outputs_reviewed=True,
            )
        assert not api.destroyed
        selected = backend.retrieve(rid, selection=["checkpoints/seed.txt"])
        assert [Path(path).read_text() for path in selected["paths"]] == ["6"]
        assert remote.pending_outputs(project, iid) == [rid]
        assert backend.retrieve(rid) == backend.retrieve(rid)
        imported = remote_evidence.verify_import(project, rid)
        assert imported["admissions"] == [seen["remote_attempts"][0]["admission"]]
        assert (
            execution._attempt_dir(project, rid, 1) / "artifacts/sum.txt"
        ).read_text() == "55"
        assert (
            vast.cleanup(
                project,
                api,
                plan["id"],
                "destroy",
                confirm_instance=iid,
                outputs_reviewed=True,
            )["state"]
            == "DESTROYED"
        )
        assert api.destroyed == [iid]
