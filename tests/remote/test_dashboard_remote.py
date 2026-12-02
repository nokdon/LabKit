"""Exercise the monitor against an enrolled host queue and its offline local journal."""

import json
from pathlib import Path

import pytest

from labkit import config, dashboard, execution, remote, remote_host, vast
from .loopback import InProcessHost
from .test_financial_acceptance import ProviderFixture, prepare


def test_dashboard_cached_observation_and_complete_paired_cohort(tmp_path, monkeypatch):
    project = tmp_path / "controller"
    project.mkdir()
    host = tmp_path / "host"
    (project / "study.py").write_text(
        "from labkit import Experiment\nwith Experiment.from_environment() as e:\n"
        '    e.log(metrics={"value": sum(range(e.seed)) + e.config["offset"]})\n'
        '    e.status("complete")\n    e.save_checkpoint("seed", str(e.seed))\n'
        '    print("observed<seed>",e.seed,flush=True)\n'
    )
    (project / "labkit.profiles.json").write_text(
        json.dumps(
            {
                "campus": {
                    "host": "lab.example.invalid",
                    "root": "/study",
                    "python": "/python",
                }
            }
        )
    )
    design = config.plan(
        {
            "name": "analytic",
            "entrypoint": "study.py",
            "seeds": [3, 9],
            "sweep": {"offset": [2, 5]},
            "tags": ["reference"],
            "checkpoints": ["seed"],
            "resources": {"max_parallel": 2},
        },
        project,
    )
    job = remote.prepare(project, design.runs(), backend="ssh", name="campus", jobs=2)
    monkeypatch.setattr(remote_host, "_start_drainer", lambda *args: None)
    monkeypatch.setattr(remote_host.resources, "discover", lambda: [])
    monkeypatch.setattr(remote, "_connection", lambda *args, **kw: InProcessHost(host))
    remote.send(project, job["batch_id"])
    execution.drain(host, batch_id=job["batch_id"], jobs=2)
    records = [remote.status(project, i) for i in job["run_ids"]]
    left, right = [row["id"] for row in records if row["seed"] == 3]
    remote.sync(project, left)
    remote.sync(project, right)
    unsynced = [row["id"] for row in records if row["seed"] == 9]
    lost, sibling = unsynced
    observed_at = {r["id"]: r["observed_at"] for r in records}
    assert all(observed_at.values())
    query = {
        "left": left,
        "right": right,
        "metric": "value",
        "step": "0",
        "method": "mean_difference",
        "batch": job["batch_id"],
    }
    with monkeypatch.context() as offline:

        def unavailable(*args, **kwargs):
            raise ConnectionError("simulated outage")

        offline.setattr(remote, "_connection", unavailable)
        with pytest.raises(ConnectionError):
            remote.status(project, lost)

        def unexpected(*args, **kwargs):
            pytest.fail("read-only dashboard attempted to contact the host or provider")

        offline.setattr(remote, "_connection", unexpected)
        offline.setattr(vast, "VastAPI", unexpected)
        overview = dashboard.overview(project)
        assert len(overview["runs"]) == 4 and overview["counts"] == {
            "SUCCEEDED": 2,
            "UNKNOWN": 1,
            "AWAITING_SYNC": 1,
        }
        assert all(
            r["backend"] == "ssh" and r["tags"] == ["reference"]
            for r in overview["runs"]
        )
        assert {r["id"]: (r["state"], r["connection"]) for r in overview["runs"]} == {
            left: ("SUCCEEDED", "REACHABLE"),
            right: ("SUCCEEDED", "REACHABLE"),
            lost: ("UNKNOWN", "UNREACHABLE"),
            sibling: ("AWAITING_SYNC", "REACHABLE"),
        }
        sibling_detail = dashboard.run_detail(project, sibling)
        assert (
            sibling_detail["cached_only"]
            and sibling_detail["remote"]["observed_at"] == observed_at[sibling]
        )
        assert sibling_detail["remote"]["remote_state"] == "SUCCEEDED"
        detail = dashboard.run_detail(project, lost)
        dashboard._check_browser_numbers(detail)
        seen = detail["remote"]
        assert (
            detail["cached_only"]
            and seen["observed_at"] == observed_at[lost]
            and seen["connection"] == "UNREACHABLE"
        )
        assert (
            seen["remote_state"] == "SUCCEEDED" and detail["run"]["state"] == "UNKNOWN"
        )
        assert "observed<seed> 9" in seen["details"]["stdout_tail"]
        assert (
            seen["details"]["checkpoint_count"] == 1
            and seen["details"]["checkpoints"][0]["name"] == "seed"
        )
        assert dashboard.run_detail(project, left)["metrics"][0]["metrics"] == {
            "value": 5
        }
        with pytest.raises(ValueError, match="cohort"):
            dashboard._response(project, "/api/pairs", query)
        remote._update(project, "UPDATE jobs SET seed=99 WHERE id=?", (unsynced[0],))
        with pytest.raises(ValueError, match="frozen design"):
            dashboard.run_detail(project, unsynced[0])
        remote._update(project, "UPDATE jobs SET seed=9 WHERE id=?", (unsynced[0],))
    refreshed_sibling = remote.status(project, sibling)
    assert refreshed_sibling["connection"] == "REACHABLE"
    assert refreshed_sibling["state"] == "AWAITING_SYNC"
    assert refreshed_sibling["observed_at"] != observed_at[sibling]
    lost_detail = dashboard.run_detail(project, lost)
    assert lost_detail["remote"]["observed_at"] == observed_at[lost]
    assert lost_detail["remote"]["connection"] == "UNREACHABLE"
    for rid in unsynced:
        remote.sync(project, rid)
    paired = dashboard._response(project, "/api/pairs", query)
    assert paired["comparison"]["results"] == {"mean_difference": -3.0}
    with execution._connection(project, write=True) as db:
        db.execute("UPDATE attempts SET duration=4444 WHERE run_id=?", (left,))
    with pytest.raises(ValueError, match="changed since transfer"):
        dashboard.run_detail(project, left)


def test_dashboard_cost_projection_contains_no_credentials_or_billing_guesses(tmp_path):
    api = ProviderFixture()
    plan_id = prepare(tmp_path, api)
    (lease,) = dashboard._rentals(tmp_path)
    assert lease["plan_id"] == plan_id and lease["state"] == "PLANNED"
    assert lease["confirmed_bill_usd"] is None and lease["hourly_usd"] == "1"
    assert set(lease).isdisjoint({"account", "key_id", "terms", "offer", "ledger"})
