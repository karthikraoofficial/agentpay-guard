"""One-time UPI on Razorpay through the API (#303), against the fake Razorpay API."""

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from adapters.razorpay.rail import RazorpayRail
from core.reconcile import RAIL_CHARGE_MISSING, sweep
from core.upi_window import run_upi_window_step
from tests.adapters.fake_razorpay import FakeRazorpay
from tests.adapters.test_razorpay_rail import KEY_ID, KEY_SECRET
from tests.adapters.test_razorpay_upi import TOKEN
from tests.api.conftest import Api
from tests.api.test_rail_webhooks import SECRET, Webhooks, event
from tests.api.test_refunds import refund_event
from tests.api.test_tenants_payers_agents import assert_problem
from tests.api.test_upi_payments import WINDOW, collect, paid, voided
from tests.conftest import make_settings
from tests.packs import phase_1_packs

BOTH = {
    "rails": ("mock", "razorpay"),
    "razorpay_key_id": KEY_ID,
    "razorpay_key_secret": KEY_SECRET,
    "razorpay_webhook_secret": SECRET,
}


@pytest.fixture
def fake() -> FakeRazorpay:
    return FakeRazorpay()


@pytest.fixture
def rail(fake: FakeRazorpay) -> RazorpayRail:
    return RazorpayRail(KEY_ID, SecretStr(KEY_SECRET), transport=fake.transport())


@pytest.fixture
def upi(api: Api, tmp_path: Path, rail: RazorpayRail) -> Webhooks:
    api.use_packs(phase_1_packs(tmp_path))
    api.use_rails(make_settings(**BOTH), {"mock": api.rail, "razorpay": rail})
    return Webhooks(api, rail_token=TOKEN)


def asked(upi: Webhooks, address: str = "success@razorpay") -> dict[str, Any]:
    response = collect(upi, paid(upi), address)
    assert response.status_code == 202, response.text
    payment: dict[str, Any] = response.json()
    return payment


def current(upi: Webhooks, payment: dict[str, Any]) -> tuple[str, str | None]:
    body = upi.payment(payment["payment_id"]).json()
    return body["status"], body["failure_code"]


def reconcile(upi: Webhooks, rail: RazorpayRail) -> None:
    sweep(upi.api.store, rail, upi.api.clock, timedelta(minutes=5), "razorpay")


def test_nothing_reaches_razorpay_until_the_payer_gives_an_address(
    upi: Webhooks, fake: FakeRazorpay
) -> None:
    assert paid(upi)["rail"] == "razorpay"
    assert fake.requests == []


@pytest.mark.parametrize("ends", ["processed", "failed"])
def test_rail_webhooks_capture_it_and_settle_its_refund(
    upi: Webhooks, fake: FakeRazorpay, ends: str
) -> None:
    payment = asked(upi)
    assert (payment["status"], payment["upi_address"]) == ("scheduled", "su•••@razorpay")

    upi.deliver(event(payment, method="upi"))

    assert current(upi, payment) == ("captured", None)
    fake.refund_status = "created"
    manage = upi.api.new_key(upi.tenant_id(), {"manage"})
    path = f"/v1/payments/{payment['payment_id']}/refunds"
    refund = upi.api.post(path, manage, {"amount": payment["amount"]}).json()
    assert refund["status"] == "pending"
    upi.deliver(refund_event(upi, refund, f"refund.{ends}"), "evt_refund")  # type: ignore[arg-type]
    [shown] = upi.payment(payment["payment_id"]).json()["refunds"]
    assert shown["status"] == ends


def refunded_at_once(upi: Webhooks, fake: FakeRazorpay) -> tuple[dict[str, Any], dict[str, Any]]:
    """A Payment a Rail webhook captured, then a refund of it before Razorpay's receipt
    search finds its order (#333)."""
    payment = asked(upi)
    upi.deliver(event(payment, method="upi"))
    assert current(upi, payment) == ("captured", None)
    fake.receipts_listed = False
    manage = upi.api.new_key(upi.tenant_id(), {"manage"})
    path = f"/v1/payments/{payment['payment_id']}/refunds"
    refund = upi.api.post(path, manage, {"amount": payment["amount"]}).json()
    return payment, refund


def test_a_refund_right_after_the_capture_does_not_wait_for_the_receipt_search(
    upi: Webhooks, fake: FakeRazorpay
) -> None:
    payment, refund = refunded_at_once(upi, fake)

    assert (refund["status"], refund["failure_code"]) == ("processed", None)
    assert len(fake.refunds[payment["rail_payment_id"]]) == 1


def test_the_sweep_finds_a_lost_refund_without_the_receipt_search(
    upi: Webhooks, rail: RazorpayRail, fake: FakeRazorpay
) -> None:
    fake.refund_times_out_after_creating = True
    payment, refund = refunded_at_once(upi, fake)
    assert refund["status"] == "pending"
    upi.api.clock.advance(timedelta(minutes=6))

    reconcile(upi, rail)

    [shown] = upi.payment(payment["payment_id"]).json()["refunds"]
    assert (shown["status"], shown["failure_code"]) == ("processed", None)


def test_a_decline_fails_it_and_voids_the_decision(upi: Webhooks) -> None:
    payment = asked(upi, "failure@razorpay")

    upi.deliver(event(payment, "payment.failed", method="upi"))

    assert current(upi, payment) == ("failed", "BAD_REQUEST_ERROR")
    assert voided(upi, payment["decision_id"])


@pytest.mark.parametrize(
    ("address", "ends"), [("success@razorpay", "captured"), ("failure@razorpay", "failed")]
)
def test_reconciliation_settles_it_when_the_webhook_is_lost(
    upi: Webhooks, rail: RazorpayRail, address: str, ends: str
) -> None:
    payment = asked(upi, address)
    upi.api.clock.advance(timedelta(minutes=6))

    reconcile(upi, rail)

    assert current(upi, payment)[0] == ends


def test_a_lost_collect_answer_is_found_and_never_asked_twice(
    upi: Webhooks, rail: RazorpayRail, fake: FakeRazorpay
) -> None:
    fake.collect_times_out_after = True
    payment = asked(upi)
    assert payment["rail_payment_id"] is None
    upi.api.clock.advance(timedelta(minutes=6))

    reconcile(upi, rail)

    assert current(upi, payment) == ("captured", None)
    assert sum(len(p) for p in fake.payments.values()) == 1


def test_a_collect_that_never_reached_razorpay_fails_and_voids(
    upi: Webhooks, rail: RazorpayRail, fake: FakeRazorpay
) -> None:
    fake.collect_fails_before = True
    payment = asked(upi)
    upi.api.clock.advance(timedelta(minutes=6))

    reconcile(upi, rail)

    assert current(upi, payment) == ("failed", RAIL_CHARGE_MISSING)
    assert voided(upi, payment["decision_id"])


def test_the_collect_expires_by_the_window_end(upi: Webhooks, fake: FakeRazorpay) -> None:
    payment = paid(upi)
    upi.api.clock.advance(timedelta(minutes=7, seconds=30))  # 7.5 of 15 minutes left

    collect(upi, payment, "success@razorpay")

    sent = [r for r in fake.requests if r.url.path.endswith("/create/upi")]
    assert b'"expiry_time":7' in sent[0].content


def test_an_address_too_late_for_razorpays_shortest_collect_is_refused(
    upi: Webhooks, fake: FakeRazorpay
) -> None:
    """Razorpay's collects last at least 5 minutes: a later one could outlive the window."""
    payment = paid(upi)
    upi.api.clock.advance(timedelta(minutes=10, seconds=1))

    response = collect(upi, payment, "success@razorpay")

    assert_problem(response, 409, "PAYMENT_WINDOW_CLOSED")
    assert fake.requests == []


def test_an_address_with_exactly_five_minutes_left_is_sent(upi: Webhooks) -> None:
    payment = paid(upi)
    upi.api.clock.advance(timedelta(minutes=10))

    assert collect(upi, payment, "success@razorpay").json()["status"] == "scheduled"


def test_no_address_by_the_window_end_fails_it(upi: Webhooks, fake: FakeRazorpay) -> None:
    payment = paid(upi)
    upi.api.clock.advance(WINDOW)

    run_upi_window_step(upi.api.store, upi.api.clock)

    assert current(upi, payment) == ("failed", "UPI_NOT_APPROVED")
    assert fake.requests == []
