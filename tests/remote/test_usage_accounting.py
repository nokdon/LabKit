"""Read-only, attributable metering uses a distinct scope from a provider invoice."""

from types import SimpleNamespace
from decimal import Decimal
import pytest
from labkit import modal_control, modal_sdk, paid_usage
from .test_modal_sdk_audit import prepare


def test_modal_observed_compute_cost_is_scoped_and_offline(tmp_path, monkeypatch):
    batch = prepare(tmp_path)

    class Provider:
        def upload(self, *args):
            pass

        def create(self, *args):
            return "sb-Observed"

    monkeypatch.setattr(modal_control, "provider", lambda _, **kwargs: Provider())
    modal_control.authorize(tmp_path, batch, confirm=batch, retain=True)
    matches = [True]

    def stats(*, since, until, group_by_tags, tags):
        assert str(until - since) == "1:00:00"
        assert set(group_by_tags) == set(tags)
        assert tags["labkit_batch"] == batch and tags["labkit_app"] == "ap-Test123"
        for valid in matches:
            yield SimpleNamespace(
                cost=Decimal("0.0356"),
                tags=tags if valid else {"labkit_batch": "other"},
            )

    app = SimpleNamespace(sandboxes=SimpleNamespace(stats=stats))
    monkeypatch.setattr(modal_sdk, "existing_app", lambda p: (None, app))
    inputs = (tmp_path, batch, "2025-01-03T08:00:00Z", "2025-01-03T09:00:00Z")
    record = paid_usage.modal_usage(*inputs)
    assert record["amount_usd"] == "0.0356"
    assert modal_control.lease_records(tmp_path)[0]["reported_usage"] == record
    assert modal_control.lease_records(tmp_path)[0]["confirmed_bill_usd"] is None
    matches[:] = [False]
    with pytest.raises(ValueError, match="tags"):
        paid_usage.modal_usage(*inputs)
    assert modal_control.lease_records(tmp_path)[0]["reported_usage"] == record
    matches.clear()
    assert paid_usage.modal_usage(*inputs)["amount_usd"] is None
    with pytest.raises(ValueError, match="UTC"):
        paid_usage.modal_usage(tmp_path, batch, "2025-01-03T08:00", "2025-01-03T09:00")
