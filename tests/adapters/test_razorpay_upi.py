"""One-time UPI on RazorpayRail through S2S collect (#303, ADR-0034), against the fake API
shaped by a probe of the real test account."""

import json
from typing import Any

import pytest
from pydantic import SecretStr

from adapters.razorpay.rail import RazorpayRail
from core.domain.money import Money
from core.domain.parties import TenantId
from core.domain.payments import PaymentId
from core.domain.rails import RailToken
from core.domain.refunds import RefundId
from core.ports import IdempotencyKey, RailCharge, RailUnavailable
from tests.adapters.fake_razorpay import FakeRazorpay

TENANT = TenantId("ten_upi")
PAYMENT = PaymentId("pmt_upi")
AMOUNT = Money(minor=1_000, currency="INR")
TOKEN = RailToken(
    rail="razorpay",
    customer_ref="cust_fake",
    token_ref="upi_once",  # noqa: S106 - not a password
    display="UPI",
    instrument_kind="upi_once",
)


@pytest.fixture
def fake() -> FakeRazorpay:
    return FakeRazorpay()


@pytest.fixture
def rail(fake: FakeRazorpay) -> RazorpayRail:
    return RazorpayRail("rzp_test_upi", SecretStr("fake"), transport=fake.transport())


def collect(rail: RazorpayRail, address: str = "success@razorpay") -> RailCharge:
    return rail.collect(TENANT, TOKEN, AMOUNT, PAYMENT, address, 7, IdempotencyKey("k"))


def sent(fake: FakeRazorpay, path: str) -> list[dict[str, Any]]:
    found = [r for r in fake.requests if r.method == "POST" and r.url.path == f"/v1{path}"]
    return [json.loads(r.content) for r in found]


def collects(fake: FakeRazorpay) -> list[dict[str, Any]]:
    return sent(fake, "/payments/create/upi")


def get(rail: RazorpayRail) -> RailCharge:
    charge = rail.get_charge(TENANT, PAYMENT)
    assert charge is not None
    return charge


def test_an_approved_collect_is_captured(fake: FakeRazorpay, rail: RazorpayRail) -> None:
    asked = collect(rail)

    assert (asked.status, asked.amount) == ("scheduled", AMOUNT)
    assert asked.rail_payment_id is not None
    found = get(rail)
    assert (found.status, found.rail_payment_id) == ("captured", asked.rail_payment_id)


def test_the_collect_names_the_payment_and_expires_with_its_window(
    fake: FakeRazorpay, rail: RazorpayRail
) -> None:
    collect(rail)

    [body] = collects(fake)
    assert body["upi"] == {"flow": "collect", "vpa": "success@razorpay", "expiry_time": 7}
    assert body["notes"]["agentpay_payment_id"] == PAYMENT
    assert (body["email"], body["contact"]) == (fake.EMAIL, fake.CONTACT)


def test_the_address_goes_only_into_the_collect(fake: FakeRazorpay, rail: RazorpayRail) -> None:
    collect(rail)

    [order] = sent(fake, "/orders")
    assert "success@razorpay" not in json.dumps(order)


def test_a_declined_collect_fails(fake: FakeRazorpay, rail: RazorpayRail) -> None:
    collect(rail, "failure@razorpay")

    found = get(rail)
    assert (found.status, found.failure_code) == ("failed", "BAD_REQUEST_ERROR")


def test_a_collect_the_payer_has_not_answered_is_scheduled(
    fake: FakeRazorpay, rail: RazorpayRail
) -> None:
    fake.collects_pending = True
    asked = collect(rail)

    found = get(rail)
    assert (found.status, found.rail_payment_id) == ("scheduled", asked.rail_payment_id)


@pytest.mark.parametrize("address", ["success@razorpay", "failure@razorpay"])
def test_a_payment_is_never_collected_twice(
    fake: FakeRazorpay, rail: RazorpayRail, address: str
) -> None:
    """Razorpay takes a second collect on an order whose payment failed."""
    collect(rail, address)
    collect(rail, "success@razorpay")

    assert len(collects(fake)) == 1
    assert fake.orders_with(PAYMENT) == 1


def test_a_collect_whose_answer_was_lost_is_found(fake: FakeRazorpay, rail: RazorpayRail) -> None:
    fake.collect_times_out_after = True
    with pytest.raises(RailUnavailable):
        collect(rail)

    assert get(rail).status == "captured"


def test_an_order_with_no_collect_is_no_charge(fake: FakeRazorpay, rail: RazorpayRail) -> None:
    """So the sweep fails the Payment rather than leave it scheduled for ever."""
    fake.collect_fails_before = True
    with pytest.raises(RailUnavailable):
        collect(rail)

    assert fake.orders_with(PAYMENT) == 1
    assert rail.get_charge(TENANT, PAYMENT) is None


@pytest.mark.parametrize("status", ["processed", "failed"])
def test_a_captured_upi_payment_refunds(
    fake: FakeRazorpay, rail: RazorpayRail, status: str
) -> None:
    fake.refund_status = status
    asked = collect(rail)

    paid = asked.rail_payment_id
    refund = rail.refund(TENANT, PAYMENT, paid, RefundId("rfd_1"), AMOUNT, IdempotencyKey("r"))

    assert refund.status == status
