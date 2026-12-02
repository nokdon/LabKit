"""Contract and failure tests. The fake transport cannot open sockets."""

import argparse
import concurrent.futures
import json
import sqlite3
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from labkit import vast, vast_cli


class FixtureAPI(vast.VastAPI):
    def __init__(self):
        self.fixture = json.loads(
            (Path(__file__).parent / "fixtures" / "vast.json").read_text()
        )
        self.rows = []
        self.calls = []
        self.drop_create_reply = False
        self.drop_cleanup = False
        self.unreachable = False

    def _request(self, method, path, body=None):
        self.calls.append((method, path, body))
        if self.unreachable:
            raise TimeoutError("fixture network unavailable")
        if path == "/api/v0/users/current":
            return self.fixture["account"]
        if path == "/api/v0/bundles":
            assert method == "POST"
            assert body["allocated_storage"] == 24 and body["type"] == "ondemand"
            return {"offers": self.fixture["offers"]}
        if path.startswith("/api/v1/instances?"):
            q = parse_qs(urlsplit(path).query)
            assert "jupyter_token" not in json.loads(q["select_cols"][0])
            filters = json.loads(q["select_filters"][0])
            rows = [
                r for r in self.rows if all(r[k] == v["eq"] for k, v in filters.items())
            ]
            offset = int(q.get("after_token", ["0"])[0])
            token = str(offset + 1) if offset + 1 < len(rows) else None
            return dict(
                success=True,
                total_instances=len(rows),
                instances=rows[offset : offset + 1],
                next_token=token,
            )
        if path == "/api/v0/asks/789":
            assert method == "PUT" and set(body) == {
                "label",
                "disk",
                "image",
                "runtype",
                "target_state",
            }
            iid = self.fixture["create"]["new_contract"] + len(self.rows)
            self.rows.append(
                {**self.fixture["instance"], "label": body["label"], "id": iid}
            )
            if self.drop_create_reply:
                raise TimeoutError("lost ack")
            return {"success": True, "new_contract": iid}
        if path.startswith("/api/v0/instances/"):
            (row,) = [r for r in self.rows if r["id"] == int(path.rsplit("/", 1)[1])]
            if method == "GET":
                return {"instances": row}
            if self.drop_cleanup:
                raise TimeoutError("reply lost, mutation not applied")
            if method == "PUT":
                assert body == {"state": "stopped"}
                row.update(actual_status="exited", intended_status="stopped")
                return {"success": True}
            if method == "DELETE":
                self.rows.remove(row)
                return {"success": True}
        raise AssertionError((method, path, body))


@pytest.fixture
def api():
    return FixtureAPI()


def dry(project, api, **kwargs):
    terms = dict(
        offer_id=789,
        image="registry.invalid/research:1",
        disk_gb=24,
        seconds=3600,
        download_gb=5,
        upload_gb=2,
        reserve_usd=".01",
        max_hourly_usd=".45",
        max_total_usd=".55",
        max_concurrent=1,
    )
    return vast.plan(project, api, **{**terms, **kwargs})


def authorize(project, api, row, **kw):
    return vast.authorize(
        project,
        api,
        row["id"],
        **{
            **dict(
                authorize_charge=row["id"],
                authorize_deadline_stop=True,
                start_watcher=lambda *_: None,
            ),
            **kw,
        },
    )


def deletes(api):
    return [c for c in api.calls if c[0] == "DELETE"]


def creates(api):
    return [c for c in api.calls if c[:2] == ("PUT", "/api/v0/asks/789")]


def test_documented_filters_units_and_whitelisted_pagination(api):
    offers = api.offers(
        gpu="RTX_4090", count=2, vram_mb=24000, reliability="0.99", disk_gb=24
    )
    assert len(offers) == 1 and offers[0]["allocated_storage_gb"] == 24
    assert api.offers(gpu="RTX_5090", count=2, disk_gb=24) == []
    assert api.offers(vram_mb=24577, disk_gb=24) == []
    api.rows = [{**api.fixture["instance"], "id": i + 1} for i in range(3)]
    result = api.instances()
    assert [r["id"] for r in result] == [1, 2, 3]
    assert "fixture-only" not in json.dumps(result)
    assert api.instance(1)["ssh_port"] == 19222 and "jupyter_token" not in api.instance(
        1
    )


def test_quote_requires_complete_prices_and_exact_caps(tmp_path, api):
    limits = dry(tmp_path, api)["terms"]
    quote = limits["estimate"]
    assert vast.Decimal(quote["estimated_total_usd"]) == vast.Decimal(".55")
    assert quote["confirmed_bill_usd"] is None
    assert not creates(api)
    for lower in (
        {"max_hourly_usd": ".44999"},
        {"max_total_usd": ".54999"},
        {"max_total_usd": "NaN"},
    ):
        with pytest.raises(ValueError):
            dry(tmp_path, api, **lower)
    del api.fixture["offers"][0]["inet_up_cost"]
    with pytest.raises(ValueError, match="incomplete"):
        dry(tmp_path, api)
    assert not creates(api)


def test_financial_authorization_is_single_use_and_repriced(tmp_path, api):
    row = dry(tmp_path, api)
    for args in ({"authorize_charge": "other"}, {"authorize_deadline_stop": False}):
        with pytest.raises(ValueError):
            authorize(tmp_path, api, row, **args)
    api.fixture["offers"][0]["inet_up_cost"] = 0.03
    with pytest.raises(ValueError, match="exceeds|changed"):
        authorize(tmp_path, api, row)
    api.fixture["offers"][0]["inet_up_cost"] = 0.02

    def run(_):
        try:
            return authorize(tmp_path, api, row)["state"]
        except ValueError:
            return "refused"

    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        assert sorted(pool.map(run, range(4))) == [
            "ACTIVE",
            "refused",
            "refused",
            "refused",
        ]
    assert len(creates(api)) == 1 and api.rows[0]["label"] == "labkit-" + row["id"]
    other = dry(tmp_path, api, max_concurrent=100)
    with pytest.raises(ValueError, match="concurrent"):
        authorize(tmp_path, api, other)
    assert len(creates(api)) == 1


def test_lost_create_never_reissues_and_recovery_requires_positive_attribution(
    tmp_path, api
):
    row = dry(tmp_path, api, max_concurrent=2)
    api.drop_create_reply = True
    with pytest.raises(ValueError, match="uncertain"):
        authorize(tmp_path, api, row)
    with pytest.raises(ValueError, match="already consumed"):
        authorize(tmp_path, api, row)
    second = dry(tmp_path, api, max_concurrent=2)
    with pytest.raises(ValueError, match="unresolved"):
        authorize(tmp_path, api, second)
    genuine = api.rows.pop()
    assert vast.reconcile(tmp_path, api, row["id"])["state"] == "UNKNOWN_CREATE"
    api.rows = [{**genuine, "id": 987, "machine_id": 9000}]
    assert vast.reconcile(tmp_path, api, row["id"], adopt=987)["instance_id"] is None
    api.rows = [genuine, {**genuine, "id": 912}]
    assert (
        vast.reconcile(tmp_path, api, row["id"], adopt=genuine["id"])["instance_id"]
        is None
    )
    api.rows = [genuine]
    assert "1544" in vast.reconcile(tmp_path, api, row["id"])["note"]
    assert vast.reconcile(tmp_path, api, row["id"], adopt=1544)["state"] == "ACTIVE"
    assert len(creates(api)) == 1


def test_deadline_and_cleanup_fail_closed(tmp_path, api, monkeypatch):
    row = dry(tmp_path, api)
    running = authorize(tmp_path, api, row)
    key, iid = row["id"], running["instance_id"]
    assert not any(c[0] == "PUT" and "/instances/" in c[1] for c in api.calls)
    monkeypatch.setattr(vast.time, "time", lambda: running["deadline"] + 1)
    api.unreachable = True
    uncertain = vast.reconcile(tmp_path, api, key, enforce_deadline=True)
    assert uncertain["observed"] == "unknown" and uncertain["state"] == "ACTIVE"
    api.unreachable = False
    api.drop_cleanup = True
    pending = vast.reconcile(tmp_path, api, key, enforce_deadline=True)
    assert pending["state"] == "STOPPING" and "unconfirmed" in pending["warning"]
    api.drop_cleanup = False
    stopped = vast.cleanup(
        tmp_path, api, key, "stop", confirm_instance=iid, retry_unconfirmed=True
    )
    assert stopped["state"] == "STOPPED" and "storage" in stopped["warning"]
    with pytest.raises(ValueError):
        with vast.submission_guard(tmp_path, iid):
            pass
    with pytest.raises(ValueError):
        vast.cleanup(tmp_path, api, key, "destroy", confirm_instance=iid)
    from labkit import remote

    monkeypatch.setattr(remote, "pending_outputs", lambda *_: ["uncopied-run"])
    with pytest.raises(ValueError, match="retrieve"):
        vast.cleanup(
            tmp_path, api, key, "destroy", confirm_instance=iid, outputs_reviewed=True
        )
    monkeypatch.setattr(remote, "pending_outputs", lambda *_: [])
    api.fixture["account"]["key_id"] += 1
    with pytest.raises(ValueError, match="scope"):
        vast.cleanup(
            tmp_path, api, key, "destroy", confirm_instance=iid, outputs_reviewed=True
        )
    api.fixture["account"]["key_id"] -= 1
    assert not deletes(api)
    api.rows[0]["label"] = "unrelated"
    with pytest.raises(ValueError, match="ownership"):
        vast.cleanup(
            tmp_path, api, key, "destroy", confirm_instance=iid, outputs_reviewed=True
        )
    api.rows[0]["label"] = "labkit-" + key
    api.drop_cleanup = True
    pending = vast.cleanup(
        tmp_path, api, key, "destroy", confirm_instance=iid, outputs_reviewed=True
    )
    assert pending["state"] == "DESTROYING" and "unconfirmed" in pending["warning"]
    api.unreachable = True
    assert vast.reconcile(tmp_path, api, key)["state"] == "DESTROYING"
    api.unreachable = False
    api.rows.clear()  # Provider eventually applied the previous destroy.
    done = vast.reconcile(tmp_path, api, key)
    assert done["state"] == "DESTROYED" and len(deletes(api)) == 1


def test_restored_or_interrupted_intent_never_blindly_resubmits(tmp_path, api):
    row = dry(tmp_path, api)
    api.rows = [{**api.fixture["instance"], "label": "labkit-" + row["id"]}]
    with pytest.raises(ValueError, match="restored"):
        authorize(tmp_path, api, row)
    assert not creates(api)
    api.rows.clear()
    with sqlite3.connect(tmp_path / ".labkit" / "vast.sqlite3") as db:
        db.execute(
            "UPDATE leases SET state='SUBMITTING'"
        )  # Process crash after durable intent.
    assert vast.reconcile(tmp_path, api, row["id"])["state"] == "UNKNOWN_CREATE"
    with pytest.raises(ValueError):
        authorize(tmp_path, api, row)


def test_watchdog_launch_failure_cannot_grant_ownership(tmp_path, api):
    row = dry(tmp_path, api)

    def failed_watchdog(*args):
        raise OSError("no process slots")

    with pytest.raises(OSError, match="slots"):
        authorize(tmp_path, api, row, start_watcher=failed_watchdog)
    review = vast.lease_records(tmp_path)[0]
    assert review["state"] == "PLANNED" and review["deadline"] is None
    api.rows = [{**api.fixture["instance"], "label": "labkit-" + row["id"]}]
    with pytest.raises(ValueError, match="restored"):
        authorize(tmp_path, api, row)
    result = vast.reconcile(tmp_path, api, row["id"], adopt=api.rows[0]["id"])
    assert result["state"] == "UNKNOWN_CREATE" and result["instance_id"] is None
    assert not creates(api)


def test_preview_needs_no_credentials_and_records_no_secrets(
    tmp_path, api, monkeypatch, capsys
):
    row = dry(tmp_path, api)
    monkeypatch.delenv("VAST_API_KEY", raising=False)
    parser = argparse.ArgumentParser()
    vast_cli.add_parser(parser.add_subparsers(dest="command"))
    for verb in ("provision", "stop", "destroy"):
        args = parser.parse_args(["cloud", "vast", verb, row["id"]])
        assert vast_cli.dispatch(tmp_path, args) == 0
        assert json.loads(capsys.readouterr().out)["dry_run"]
    assert b"fixture-only" not in (tmp_path / ".labkit" / "vast.sqlite3").read_bytes()


def test_hard_process_loss_after_mock_acceptance_is_recoverable(tmp_path, api):
    import multiprocessing
    import os

    row = dry(tmp_path, api)
    order = tmp_path / "accepted-provider-record.json"

    class KilledAfterPurchase(FixtureAPI):
        def _create(self, plan_id, terms):
            super()._create(plan_id, terms)
            order.write_text(json.dumps(self.rows))
            os._exit(73)

    process = multiprocessing.get_context("fork").Process(
        target=authorize, args=(tmp_path, KilledAfterPurchase(), row)
    )
    process.start()
    process.join(15)
    assert process.exitcode == 73
    recorded = vast.lease_records(tmp_path)[0]
    assert recorded["state"] == "SUBMITTING" and recorded["deadline"] is not None
    with pytest.raises(ValueError, match="already consumed"):
        authorize(tmp_path, api, row)
    api.rows = json.loads(order.read_text())
    recovered = vast.reconcile(tmp_path, api, row["id"], adopt=api.rows[0]["id"])
    assert (
        recovered["state"] == "ACTIVE" and recovered["deadline"] == recorded["deadline"]
    )
    assert not creates(api)


def test_lost_research_catalog_cannot_enable_destruction(tmp_path, api):
    row = authorize(tmp_path, api, dry(tmp_path, api))
    with vast.submission_guard(tmp_path, row["instance_id"], ["df" * 16]):
        pass  # Simulate the independent catalog being lost before remote collection.
    with pytest.raises(ValueError, match="missing remote run journal"):
        vast.cleanup(
            tmp_path,
            api,
            row["id"],
            "destroy",
            confirm_instance=row["instance_id"],
            outputs_reviewed=True,
        )
    assert not deletes(api)


def test_preview_through_installed_cli_without_account(
    tmp_path, api, monkeypatch, capsys
):
    from labkit.cli import main

    row = dry(tmp_path, api)
    monkeypatch.delenv("VAST_API_KEY", raising=False)
    assert (
        main(["--project", str(tmp_path), "cloud", "vast", "provision", row["id"]]) == 0
    )
    assert json.loads(capsys.readouterr().out)["lease"]["state"] == "PLANNED"


def test_invalid_credential_is_never_embedded_in_errors():
    sentinel = "fake-sensitive-marker"
    with pytest.raises(ValueError) as info:
        vast.VastAPI(token=sentinel + "\r\n")
    assert sentinel not in str(info.value)


def test_inventory_ownership_requires_current_account_and_contract(tmp_path, api):
    authorize(tmp_path, api, dry(tmp_path, api))
    assert vast.inventory(tmp_path, api)[0]["ownership"] == "recorded-dedicated"
    api.fixture["account"]["key_id"] += 1
    assert vast.inventory(tmp_path, api)[0]["ownership"] == "external-or-shared"
    api.fixture["account"]["key_id"] -= 1
    api.rows[0]["label"] = "another-experiment"
    assert vast.inventory(tmp_path, api)[0]["ownership"] == "external-or-shared"


def test_fresh_admission_binds_registered_attempts_and_expiry(
    tmp_path, api, monkeypatch
):
    lease = authorize(tmp_path, api, dry(tmp_path, api))
    iid, ids = lease["instance_id"], ["27" * 16]
    with vast.submission_guard(tmp_path, iid, ids) as deadline:
        assert deadline == lease["deadline"]
        assert vast.admission_deadline(tmp_path, iid, ids) == deadline
    with pytest.raises(ValueError, match="reservation"):
        vast.admission_deadline(tmp_path, iid, ["19" * 16])
    with vast.submission_guard(tmp_path, iid + 1, ids) as externally_managed:
        assert externally_managed is None
        assert vast.admission_deadline(tmp_path, iid + 1, ids) is None
    monkeypatch.setattr(vast.time, "time", lambda: deadline + 0.1)
    with pytest.raises(ValueError, match="deadline"):
        vast.admission_deadline(tmp_path, iid, ids)


def test_scoped_report_filters_utc_pages_and_counts_parent_only(
    tmp_path, monkeypatch, capsys
):
    start, end = 1767225600, 1769904000  # January 2026, exclusive end

    class Charges(FixtureAPI):
        def __init__(self):
            super().__init__()
            self.pages = []
            self.filters = []
            self.offsets = []

        def _request(self, method, path, body=None):
            if path.startswith("/api/v0/charges?"):
                assert method == "GET" and body is None
                query = parse_qs(urlsplit(path).query)
                self.filters.append(json.loads(query["select_filters"][0]))
                assert query["format"] == ["table"]
                token = query.get("after_token", [None])[0]
                self.offsets.append(token)
                return self.pages[0 if token is None else 1]
            return super()._request(method, path, body)

    api = Charges()
    lease = authorize(tmp_path, api, dry(tmp_path, api))
    key = lease["id"]
    row = dict(
        type="instance",
        source="instance-1544",
        start=start,
        end=end - 1,
        amount=vast.Decimal("0.49123"),
        description="private billing description",
        items=[dict(amount="0.49123")],
    )
    other = {**row, "source": "instance-947", "amount": 29}
    first = dict(success=True, count=1, total=2, next_token="page2", results=[other])
    last = dict(success=True, count=1, total=2, next_token=None, results=[row])
    api.pages = [first, last]
    result = vast.reported_usage(tmp_path, api, key, "2026-01-01", "2026-02-01")
    assert result["amount_usd"] == "0.49123" and "1544" in result["scope"]
    assert api.offsets == [None, "page2"]
    assert all(
        f == {"day": {"gte": start, "lte": end - 1}, "type": {"in": ["instance"]}}
        for f in api.filters
    )
    assert vast.lease_records(tmp_path)[0]["reported_usage"] == result
    from labkit import dashboard

    assert dashboard._rentals(tmp_path)[0]["reported_usage"] == result
    assert (
        b"private billing description"
        not in (tmp_path / ".labkit" / "vast.sqlite3").read_bytes()
    )
    for corrupt in (
        {**last, "total": 3},
        {**last, "count": 0},
        {**last, "next_token": "page2"},
        {**last, "results": [other]},
        {**last, "results": [{**row, "type": "volume"}]},
        {**last, "results": [{**row, "end": end + 1}]},
        {**last, "results": [{**row, "amount": "NaN"}]},
        {**last, "results": [{**row, "currency": "EUR"}]},
    ):
        api.pages = [first, corrupt]
        with pytest.raises(ValueError):
            vast.reported_usage(tmp_path, api, key, "2026-01-01", "2026-02-01")
        assert vast.lease_records(tmp_path)[0]["reported_usage"] == result
    api.pages = [{**first, "count": 0, "total": 0, "next_token": None, "results": []}]
    assert (
        vast.reported_usage(tmp_path, api, key, "2026-01-01", "2026-02-01")[
            "amount_usd"
        ]
        is None
    )
    api.pages = [{**last, "total": 1, "results": [{**row, "amount": 0}]}]
    from labkit.cli import main

    monkeypatch.setattr(vast, "VastAPI", lambda: api)
    assert (
        main(
            [
                "--project",
                str(tmp_path),
                "cloud",
                "vast",
                "usage",
                key,
                "--since",
                "2026-01-01",
                "--until",
                "2026-02-01",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["amount_usd"] == "0"
    n = len(api.offsets)
    api.fixture["account"]["key_id"] += 1
    with pytest.raises(ValueError, match="scope"):
        vast.reported_usage(tmp_path, api, key, "2026-01-01", "2026-02-01")
    with pytest.raises(ValueError, match="completed UTC"):
        vast.reported_usage(tmp_path, api, key, "2200-01-01", "2200-02-01")
    assert len(api.offsets) == n
