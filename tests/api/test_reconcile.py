"""The reconciliation sweep (#82): a plain function, run with MockRail and a movable
Clock, with no Temporal. It finds Payments still scheduled after the age in settings,
asks the rail, and applies the same transition a rail webhook does."""

import asyncio
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from adapters.memory.rail import MockRail
from adapters.postgres.store import PostgresStore
from core.domain.payments import PaymentId
from core.ports import TenantId
from core.reconcile import sweep
from tests.api.conftest import Api
from tests.api.test_payments import CrashesBeforeCharging, LagsTwoMinutes, Payments
from tests.api.test_rail_webhooks import SECRET, Webhooks, event
from tests.conftest import make_settings
from tests.packs import phase_1_packs

AGE = timedelta(minutes=10)


@pytest.fixture
def payments(api: Api, tmp_path: Path) -> Payments:
    api.use_packs(phase_1_packs(tmp_path))
    return Payments(api)


def paid(payments: Payments) -> dict[str, Any]:
    payment: dict[str, Any] = payments.pay(payments.allow()["decision_id"]).json()
    assert payment["status"] == "scheduled"
    return payment


def settle(payments: Payments, payment: dict[str, Any]) -> None:
    payments.api.rail.settle(payments.tenant_id(), PaymentId(payment["payment_id"]))


def run(api: Api) -> Any:
    return sweep(api.store, api.rail, api.clock, AGE)


def statuses(payments: Payments) -> list[str]:
    return [r.payment.status for r in payments.chain() if r.kind == "payment"]


def test_a_payment_the_rail_captured_is_captured_with_one_audit_record(
    payments: Payments,
) -> None:
    payment = paid(payments)
    settle(payments, payment)
    payments.api.clock.advance(timedelta(minutes=11))

    run(payments.api)

    current = payments.payment(payment["payment_id"]).json()
    assert current["status"] == "captured"
    assert statuses(payments) == ["scheduled", "captured"]
    assert payments.chain()[-1].payment.rail_payment_id == payment["rail_payment_id"]


def test_a_payment_the_rail_failed_is_failed_and_voided(api: Api, tmp_path: Path) -> None:
    api.use_packs(phase_1_packs(tmp_path))
    payments = Payments(api, rail_token=MockRail.token_that_fails())
    payment = paid(payments)
    settle(payments, payment)
    api.clock.advance(timedelta(minutes=11))

    run(api)

    current = payments.payment(payment["payment_id"]).json()
    assert (current["status"], current["failure_code"]) == ("failed", "BAD_REQUEST_ERROR")
    assert payments.chain()[-1].kind == "void"


def test_a_payment_scheduled_five_minutes_ago_is_not_touched(payments: Payments) -> None:
    payment = paid(payments)
    settle(payments, payment)
    payments.api.clock.advance(timedelta(minutes=5))

    run(payments.api)

    assert payments.payment(payment["payment_id"]).json()["status"] == "scheduled"
    assert payments.payment(payment["payment_id"]).json()["rail_payment_id"] is not None


def test_a_payment_still_scheduled_at_the_rail_stays_scheduled(payments: Payments) -> None:
    payment = paid(payments)
    payments.api.clock.advance(timedelta(minutes=11))

    run(payments.api)
    run(payments.api)

    assert payments.payment(payment["payment_id"]).json()["status"] == "scheduled"
    assert statuses(payments) == ["scheduled"]


def test_a_sweep_and_a_webhook_give_one_transition(api: Api, tmp_path: Path) -> None:
    api.use_packs(phase_1_packs(tmp_path))
    api.use_settings(make_settings(razorpay_webhook_secret=SECRET))
    hooks = Webhooks(api)
    first, second = hooks.paid(), hooks.paid()
    for payment in (first, second):
        settle(hooks, payment)
    api.clock.advance(timedelta(minutes=11))

    hooks.deliver(event(first), "evt_first")  # webhook, then sweep
    run(api)
    hooks.deliver(event(second), "evt_second")  # sweep, then webhook

    assert [hooks.status(p) for p in (first, second)] == ["captured", "captured"]
    assert statuses(hooks) == ["scheduled", "scheduled", "captured", "captured"]


class FlakyRail(MockRail):
    """A rail whose lookup fails for one Payment."""

    def __init__(self) -> None:
        super().__init__()
        self.broken: PaymentId | None = None

    def get_charge(self, tenant_id: TenantId, payment_id: PaymentId):  # type: ignore[no-untyped-def]
        if payment_id == self.broken:
            raise ConnectionError("rail unreachable")
        return super().get_charge(tenant_id, payment_id)


def test_a_rail_error_leaves_that_payment_scheduled_and_the_sweep_goes_on(
    api: Api, tmp_path: Path
) -> None:
    api.rail = FlakyRail()
    api.use_packs(phase_1_packs(tmp_path))
    payments = Payments(api)
    broken, fine = paid(payments), paid(payments)
    for payment in (broken, fine):
        settle(payments, payment)
    api.rail.broken = PaymentId(broken["payment_id"])
    api.clock.advance(timedelta(minutes=11))

    run(api)

    assert payments.payment(broken["payment_id"]).json()["status"] == "scheduled"
    assert payments.payment(fine["payment_id"]).json()["status"] == "captured"

    api.rail.broken = None
    run(api)  # retried on the next sweep
    assert payments.payment(broken["payment_id"]).json()["status"] == "captured"


def exact_counts(api: Api) -> None:
    if isinstance(api.store, PostgresStore):
        pytest.skip("the sweep counts every Tenant's Payments in the shared test database")


def test_a_sweep_counts_its_errors_and_what_it_left_unsettled(api: Api, tmp_path: Path) -> None:
    exact_counts(api)
    api.rail = FlakyRail()
    api.use_packs(phase_1_packs(tmp_path))
    payments = Payments(api)
    broken, waiting, fine = paid(payments), paid(payments), paid(payments)
    for payment in (broken, fine):
        settle(payments, payment)
    api.rail.broken = PaymentId(broken["payment_id"])
    api.clock.advance(timedelta(minutes=11))

    result = run(api)

    assert (result.checked, result.errors) == (3, 1)
    assert (result.unsettled_payments, result.unsettled_refunds) == (2, 0)  # broken, waiting
    assert waiting["status"] == "scheduled"


def test_a_payment_the_rail_never_saw_is_failed_and_voided(api: Api, tmp_path: Path) -> None:
    api.rail = CrashesBeforeCharging()
    api.use_packs(phase_1_packs(tmp_path))
    payments = Payments(api)
    decision = payments.allow()
    with pytest.raises(RuntimeError, match="process died"):
        payments.pay(decision["decision_id"], key="pay-1")
    payment_id = payments.chain()[-1].payment.payment_id
    api.clock.advance(timedelta(minutes=11))

    run(api)

    current = payments.payment(payment_id).json()
    assert (current["status"], current["failure_code"]) == ("failed", "RAIL_CHARGE_MISSING")
    assert payments.chain()[-1].kind == "void"
    assert api.rail.charges_made == 0  # never charged late


class LosesCharges(MockRail):
    """A rail that, for one Payment, answers that it has no charge it did make."""

    def __init__(self) -> None:
        super().__init__()
        self.lost: PaymentId | None = None

    def get_charge(self, tenant_id: TenantId, payment_id: PaymentId):  # type: ignore[no-untyped-def]
        if payment_id == self.lost:
            return None
        return super().get_charge(tenant_id, payment_id)


def test_a_missing_charge_for_a_payment_the_rail_answered_is_retried_not_failed(
    api: Api, tmp_path: Path
) -> None:
    api.rail = LosesCharges()
    api.use_packs(phase_1_packs(tmp_path))
    payments = Payments(api)
    payment = paid(payments)  # the rail answered: it has a rail payment id
    api.rail.lost = PaymentId(payment["payment_id"])
    api.clock.advance(timedelta(minutes=11))

    run(api)

    assert payments.payment(payment["payment_id"]).json()["status"] == "scheduled"
    assert [r.kind for r in payments.chain()].count("void") == 0


def test_a_late_retry_leaves_a_payment_the_rail_never_saw_to_the_sweep(
    api: Api, tmp_path: Path
) -> None:
    api.rail = CrashesBeforeCharging()
    api.use_packs(phase_1_packs(tmp_path))
    payments = Payments(api)
    decision = payments.allow()
    with pytest.raises(RuntimeError, match="process died"):
        payments.pay(decision["decision_id"], key="pay-1")
    api.clock.advance(timedelta(minutes=6))  # past half the sweep's 10 minutes

    late = payments.pay(decision["decision_id"], key="pay-1")

    assert late.headers["Idempotent-Replayed"] == "true"
    assert (late.json()["status"], late.json()["rail_payment_id"]) == ("scheduled", None)
    assert api.rail.charges_made == 0
    api.clock.advance(timedelta(minutes=5))
    run(api)
    assert payments.payment(late.json()["payment_id"]).json()["status"] == "failed"


def test_the_sweep_waits_out_the_rails_lookup_lag(api: Api, tmp_path: Path) -> None:
    api.rail = LagsTwoMinutes()
    api.use_packs(phase_1_packs(tmp_path))
    payments = Payments(api)
    payment = paid(payments)
    settle(payments, payment)
    api.clock.advance(timedelta(seconds=90))

    sweep(api.store, api.rail, api.clock, older_than=timedelta(seconds=60))

    assert payments.payment(payment["payment_id"]).json()["status"] == "scheduled"
    api.clock.advance(timedelta(seconds=31))
    sweep(api.store, api.rail, api.clock, older_than=timedelta(seconds=60))
    assert payments.payment(payment["payment_id"]).json()["status"] == "captured"


def test_the_sweep_finds_payments_in_every_tenant(payments: Payments) -> None:
    other = Payments(payments.api, "other")
    mine, theirs = paid(payments), paid(other)
    settle(payments, mine)
    settle(other, theirs)
    payments.api.clock.advance(timedelta(minutes=11))

    run(payments.api)

    assert payments.payment(mine["payment_id"]).json()["status"] == "captured"
    assert other.payment(theirs["payment_id"]).json()["status"] == "captured"


# --- The worker ---------------------------------------------------------------------


class _Stop(Exception):
    pass


def test_the_worker_sweeps_on_its_interval(
    payments: Payments, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workflows import worker

    payment = paid(payments)
    settle(payments, payment)
    payments.api.clock.advance(timedelta(minutes=11))
    waits: list[float] = []

    async def stop_after_one_pass(seconds: float) -> None:
        waits.append(seconds)
        raise _Stop

    monkeypatch.setattr(worker.asyncio, "sleep", stop_after_one_pass)
    settings = make_settings(reconcile_interval_seconds=300, reconcile_after_seconds=600)

    with pytest.raises(_Stop):
        asyncio.run(
            worker.sweep_forever(
                payments.api.store,
                {"mock": payments.api.rail},
                payments.api.clock,
                settings,
                payments.api.telemetry,
            )
        )

    assert payments.payment(payment["payment_id"]).json()["status"] == "captured"
    assert waits == [300]


def test_each_worker_sweep_reports_its_metrics(
    api: Api, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from workflows import worker

    exact_counts(api)
    api.rail = FlakyRail()
    api.use_packs(phase_1_packs(tmp_path))
    payments = Payments(api)
    broken = paid(payments)
    api.rail.broken = PaymentId(broken["payment_id"])
    api.clock.advance(timedelta(minutes=11))

    async def stop(seconds: float) -> None:
        raise _Stop

    monkeypatch.setattr(worker.asyncio, "sleep", stop)
    with pytest.raises(_Stop):
        asyncio.run(
            worker.sweep_forever(
                api.store, {"mock": api.rail}, api.clock, make_settings(), api.telemetry
            )
        )

    telemetry = api.telemetry
    assert telemetry.last("agentpay.sweep.checked") == 1
    assert telemetry.last("agentpay.sweep.errors") == 1
    assert telemetry.last("agentpay.payments.unsettled") == 1
    assert telemetry.last("agentpay.refunds.unsettled") == 0
    assert telemetry.last("agentpay.payments.captured_after_failure") == 0  # #344
    swept = [
        m
        for m in telemetry.metrics
        if m.name.startswith(("agentpay.sweep", "agentpay.pay", "agentpay.ref"))
    ]
    assert {m.kind for m in swept} == {"gauge"}
    assert all(m.attributes == {} for m in swept)  # nothing about a Payment


def test_the_worker_does_not_sweep_the_mock_rail(api: Api) -> None:
    from workflows import worker

    assert worker.sweep_rails(make_settings(rail="mock"), api.store) == {}


def test_the_worker_sweeps_razorpay(api: Api) -> None:
    from adapters.razorpay.rail import RazorpayRail
    from workflows import worker

    settings = make_settings(
        rail="razorpay",
        razorpay_key_id="rzp_test_AbCdEf123456",
        razorpay_key_secret="rzp-secret",  # noqa: S106
        razorpay_webhook_secret="whsec",  # noqa: S106
    )

    assert isinstance(worker.sweep_rails(settings, api.store)["razorpay"], RazorpayRail)
