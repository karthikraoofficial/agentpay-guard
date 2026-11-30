"""One-time UPI on the real Razorpay test account (#303), under `-m contract` only. Needs the
test keys, S2S UPI enabled on the account, and a customer ref (a customer never expires, so
an old one from `python -m adapters.razorpay.wizard` will do)."""

import secrets
import time

import pytest

from adapters.razorpay.api import RazorpayApi
from adapters.razorpay.checkout import RazorpayCheckout
from adapters.razorpay.rail import RazorpayRail
from core.domain.money import Money
from core.domain.parties import TenantId
from core.domain.payments import PaymentId
from core.domain.rails import RailToken
from core.domain.refunds import RefundId
from core.ports import IdempotencyKey, RailCharge
from core.settings import get_settings

pytestmark = pytest.mark.contract

TENANT = TenantId("ten_upi_contract")
AMOUNT = Money(minor=1_000, currency="INR")


@pytest.fixture
def token() -> RailToken:
    settings = get_settings()
    customer = settings.razorpay_test_customer_ref
    if None in (settings.razorpay_key_id, settings.razorpay_key_secret) or customer is None:
        pytest.skip("no Razorpay test keys or test customer")
    return RailToken(
        rail="razorpay",
        customer_ref=customer,
        token_ref="upi_once",  # noqa: S106 - not a password
        display="UPI",
        instrument_kind="upi_once",
    )


def settled(
    rail: RazorpayRail, token: RailToken, address: str, minutes: int
) -> tuple[PaymentId, RailCharge]:
    payment_id = PaymentId(f"pmt_upi_{secrets.token_hex(6)}")
    asked = rail.collect(
        TENANT, token, AMOUNT, payment_id, address, minutes, IdempotencyKey(payment_id)
    )
    assert asked.status == "scheduled", asked
    deadline = time.monotonic() + rail.lookup_lag.total_seconds()
    while time.monotonic() < deadline:
        found = rail.get_charge(TENANT, payment_id)
        if found is not None and found.status != "scheduled":
            assert found.rail_payment_id == asked.rail_payment_id
            return payment_id, found
        time.sleep(3)
    pytest.fail(f"{payment_id} never settled within the lookup lag")


def test_success_is_captured_and_refunds(token: RailToken) -> None:
    rail = RazorpayRail.from_settings(get_settings())

    payment_id, charge = settled(rail, token, "success@razorpay", 5)  # the shortest expiry

    assert (charge.status, charge.amount) == ("captured", AMOUNT)
    refund_id = RefundId(f"rfd_{secrets.token_hex(6)}")
    paid = charge.rail_payment_id
    refund = rail.refund(TENANT, payment_id, paid, refund_id, AMOUNT, IdempotencyKey("r"))
    assert refund.status in ("pending", "processed")
    assert rail.refund(TENANT, payment_id, paid, refund_id, AMOUNT, IdempotencyKey("r")) is not None
    found = rail.get_refund(TENANT, payment_id, paid, refund_id)
    assert found is not None and found.rail_refund_id == refund.rail_refund_id


def test_a_refund_works_before_the_receipt_search_lists_the_order(token: RailToken) -> None:
    """What F12 does on the hosted demo: the webhook captures it in about a second (#333)."""
    settings = get_settings()
    rail = RazorpayRail.from_settings(settings)
    assert settings.razorpay_key_id is not None and settings.razorpay_key_secret is not None
    api = RazorpayApi(settings.razorpay_key_id, settings.razorpay_key_secret)
    payment_id = PaymentId(f"pmt_upi_{secrets.token_hex(6)}")
    key = IdempotencyKey(payment_id)
    asked = rail.collect(TENANT, token, AMOUNT, payment_id, "success@razorpay", 5, key)
    paid = asked.rail_payment_id
    deadline = time.monotonic() + 15
    while api.get(f"/payments/{paid}")["status"] != "captured":
        assert time.monotonic() < deadline, f"{paid} wasn't captured in 15 s"
        time.sleep(0.5)
    if rail.orders_for(payment_id) > 0:
        pytest.skip("the receipt search wasn't behind this time")

    refund_id = RefundId(f"rfd_{secrets.token_hex(6)}")
    refund = rail.refund(TENANT, payment_id, paid, refund_id, AMOUNT, IdempotencyKey("r"))

    assert refund.status in ("pending", "processed"), refund
    found = rail.get_refund(TENANT, payment_id, paid, refund_id)
    assert found is not None and found.rail_refund_id == refund.rail_refund_id


def test_failure_is_failed_and_never_collected_again(token: RailToken) -> None:
    rail = RazorpayRail.from_settings(get_settings())

    payment_id, charge = settled(rail, token, "failure@razorpay", 15)

    assert (charge.status, charge.failure_code) == ("failed", "BAD_REQUEST_ERROR")
    again = rail.collect(
        TENANT, token, AMOUNT, payment_id, "success@razorpay", 15, IdempotencyKey("again")
    )
    assert again == charge


def test_the_demos_own_upi_token_is_one_razorpay_collects_on() -> None:
    """Real UPI mode (#304): the customer `POST /v1/demo/upi-tokens` names is accepted, and
    asking again names the same one."""
    settings = get_settings()
    if None in (settings.razorpay_key_id, settings.razorpay_key_secret):
        pytest.skip("no Razorpay test keys")
    checkout = RazorpayCheckout.from_settings(settings)
    made = checkout.upi_token()

    assert checkout.upi_token() == made
    _, charge = settled(RazorpayRail.from_settings(settings), made, "success@razorpay", 5)
    assert (charge.status, charge.amount) == ("captured", AMOUNT)
