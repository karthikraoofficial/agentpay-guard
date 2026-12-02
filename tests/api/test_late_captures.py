"""A Late capture (#344): the rail reports a capture for a Payment the Guard has already
failed. The Payment stays failed, but the capture is kept, the sweep counts the ones from
the last 24 hours, and an alert fires on any, so an operator refunds it at the rail."""

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from adapters.memory.rail import MockRail
from core.domain.payments import PaymentId
from core.reconcile import SweepResult, sweep
from tests.api.conftest import Api
from tests.api.test_rail_webhooks import SECRET, Webhooks, event
from tests.conftest import make_settings
from tests.packs import phase_1_packs

AGE = timedelta(minutes=10)


@pytest.fixture
def hooks(api: Api, tmp_path: Path) -> Webhooks:
    api.use_packs(phase_1_packs(tmp_path))
    api.use_settings(make_settings(razorpay_webhook_secret=SECRET))
    return Webhooks(api, rail_token=MockRail.token_that_is_refused())


def failed(hooks: Webhooks) -> dict[str, Any]:
    payment: dict[str, Any] = hooks.pay(hooks.allow()["decision_id"]).json()
    assert payment["status"] == "failed"
    return payment


def swept(hooks: Webhooks) -> SweepResult:
    return sweep(hooks.api.store, hooks.api.rail, hooks.api.clock, AGE)


def test_a_capture_after_a_payment_failed_is_counted_by_the_sweep(hooks: Webhooks) -> None:
    payment = failed(hooks)
    before = swept(hooks).late_captures

    hooks.deliver(event(payment | {"rail_payment_id": "pay_surprise"}), "evt_surprise")

    assert hooks.status(payment) == "failed"
    assert swept(hooks).late_captures == before + 1


def kept(hooks: Webhooks, payment: dict[str, Any]) -> tuple[Any, int]:
    """The Payment as stored, and how many Audit records its Decision has."""
    with hooks.api.store.transaction(hooks.tenant_id()) as tx:
        stored = tx.get_payment(PaymentId(payment["payment_id"]))
        records = tx.audit_records_for({payment["decision_id"]}, 1_000_000)
    return stored, len(records)


def test_the_rails_payment_id_is_kept_and_nothing_else_changes(hooks: Webhooks) -> None:
    payment = failed(hooks)
    _, records = kept(hooks, payment)
    surprise = event(payment | {"rail_payment_id": "pay_surprise"})

    hooks.deliver(surprise, "evt_surprise")
    stored, after = kept(hooks, payment)
    hooks.deliver(event(payment | {"rail_payment_id": "pay_again"}), "evt_again")
    again, _ = kept(hooks, payment)

    assert stored is not None and stored.status == "failed"
    assert stored.late_capture_rail_payment_id == "pay_surprise"
    assert stored.late_captured_at == hooks.api.clock.now()
    assert after == records  # no Audit record, so no second Void either
    assert again == stored  # the first late capture is the one kept


def test_it_is_counted_for_a_day_then_no_more(hooks: Webhooks) -> None:
    payment = failed(hooks)
    hooks.deliver(event(payment | {"rail_payment_id": "pay_surprise"}), "evt_surprise")
    counted = swept(hooks).late_captures
    assert counted >= 1

    hooks.api.clock.advance(timedelta(hours=24) - timedelta(seconds=1))
    assert swept(hooks).late_captures == counted

    hooks.api.clock.advance(timedelta(seconds=2))
    assert swept(hooks).late_captures < counted  # other tests' share the store and the clock
