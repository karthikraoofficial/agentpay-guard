"""Card registrations against real Razorpay test mode (#301): not in CI, and skipped without
the key. Makes one ₹1 test order, which nobody pays; paying it needs a person in Checkout."""

import time
import uuid

import pytest

from adapters.razorpay.checkout import RazorpayCheckout
from core.domain.parties import TenantId
from core.ports import IdempotencyKey
from core.settings import get_settings

pytestmark = pytest.mark.contract
TENANT = TenantId("ten_contract_tests")
LISTED_AFTER_SECONDS = 60


@pytest.fixture
def checkout() -> RazorpayCheckout:
    settings = get_settings()
    if settings.razorpay_key_id is None or settings.razorpay_key_secret is None:
        pytest.skip("needs AGENTPAY_RAZORPAY_KEY_ID and AGENTPAY_RAZORPAY_KEY_SECRET")
    return RazorpayCheckout.from_settings(settings)


def test_a_registration_is_begun_read_back_and_found_by_its_key(
    checkout: RazorpayCheckout,
) -> None:
    key = IdempotencyKey(f"contract-{uuid.uuid4().hex}")

    begun = checkout.start(TENANT, key)

    assert begun.amount.minor == 100
    assert begun.rail_token is None
    assert checkout.find(TENANT, begun.registration_id) == begun
    assert checkout.find(TenantId("ten_other"), begun.registration_id) is None
    # A retry after Razorpay's search lists the order finds it by its receipt (ADR-0014).
    time.sleep(LISTED_AFTER_SECONDS)
    assert checkout.start(TENANT, key) == begun


def test_an_order_razorpay_doesnt_know_is_no_registration(checkout: RazorpayCheckout) -> None:
    assert checkout.find(TENANT, "order_AAAAAAAAAAAAAA") is None
