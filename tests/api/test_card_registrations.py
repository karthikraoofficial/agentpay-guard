"""Real card mode's demo endpoints (#301, ADR-0035): the Payer registers a card through
Razorpay Checkout, for the Demo Tenant only. Against the fake Razorpay API."""

import hashlib
import hmac
import json
from dataclasses import dataclass
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from adapters.memory.rail import MockRail
from adapters.razorpay.checkout import RazorpayCheckout
from adapters.razorpay.rail import RazorpayRail
from api.admin import create_tenant
from core.domain.parties import TenantId
from core.domain.rails import RailToken
from tests.adapters.fake_razorpay import FakeRazorpay
from tests.adapters.test_razorpay_rail import KEY_ID, KEY_SECRET
from tests.api.conftest import Api
from tests.api.test_rail_webhooks import SECRET, event
from tests.api.test_tenants_payers_agents import assert_problem
from tests.conftest import make_settings

PATH = "/v1/demo/card-registrations"


def razorpay_settings(tenant_id: str, **overrides: Any) -> Any:
    return make_settings(
        rails=("mock", "razorpay"),
        razorpay_key_id=KEY_ID,
        razorpay_key_secret=KEY_SECRET,
        razorpay_webhook_secret=SECRET,
        demo_controls_tenant_id=tenant_id,
        **overrides,
    )


@dataclass
class Demo:
    api: Api
    fake: FakeRazorpay
    tenant_id: TenantId
    agent_key: str
    tenant_key: dict[str, str]

    def start(self, key: str | None = None) -> httpx.Response:
        headers = dict(self.tenant_key)
        if key is not None:
            headers["Idempotency-Key"] = key
            response: httpx.Response = self.api.client.post(PATH, headers=headers)
            return response
        response = self.api.post(PATH, headers)
        return response

    def read(self, order_id: str) -> httpx.Response:
        response: httpx.Response = self.api.client.get(
            f"{PATH}/{order_id}", headers=self.tenant_key
        )
        return response

    def deliver(self, body: dict[str, Any]) -> httpx.Response:
        raw = json.dumps(body).encode()
        signature = hmac.new(SECRET.encode(), raw, hashlib.sha256).hexdigest()
        response: httpx.Response = self.api.client.post(
            "/v1/rail/razorpay/webhooks",
            content=raw,
            headers={"X-Razorpay-Signature": signature, "X-Razorpay-Event-Id": "evt_reg"},
        )
        return response


@pytest.fixture
def demo(api: Api) -> Demo:
    tenant_id, agent_key, tenant_key = create_tenant(api.store, "Demo", live=False, clock=api.clock)
    api.tenants.append(tenant_id)
    fake = FakeRazorpay(now=int(api.clock.now().timestamp()))
    secret = SecretStr(KEY_SECRET)
    api.use_rails(
        razorpay_settings(tenant_id),
        {
            "mock": MockRail(),
            "razorpay": RazorpayRail(KEY_ID, secret, transport=fake.transport()),
        },
        card_checkout=RazorpayCheckout(KEY_ID, secret, transport=fake.transport()),
    )
    return Demo(api, fake, tenant_id, agent_key, {"Authorization": f"Bearer {tenant_key}"})


def test_a_registration_is_what_checkout_needs_to_open(demo: Demo) -> None:
    response = demo.start()

    assert response.status_code == 201, response.text
    body = response.json()
    assert body == {
        "registration_id": demo.fake.orders[0]["id"],
        "key_id": KEY_ID,
        "customer_ref": "cust_fake000001",
        "amount": {"minor": 100, "currency": "INR"},
        "status": "pending",
        "charge_id": None,
        "rail_token": None,
    }
    assert KEY_SECRET not in response.text


def test_it_stays_pending_until_the_payer_pays_in_checkout(demo: Demo) -> None:
    order_id = demo.start().json()["registration_id"]

    assert demo.read(order_id).json()["status"] == "pending"


def test_a_failed_try_in_checkout_leaves_it_pending(demo: Demo) -> None:
    order_id = demo.start().json()["registration_id"]
    demo.fake.complete_checkout(order_id, "failed")

    assert demo.read(order_id).json()["status"] == "pending"


def test_paying_it_in_checkout_gives_the_rail_token_and_the_charge(demo: Demo) -> None:
    order_id = demo.start().json()["registration_id"]
    token = demo.fake.complete_checkout(order_id)

    body = demo.read(order_id).json()

    assert body["status"] == "registered"
    assert body["charge_id"] == demo.fake.payments[order_id][0]["id"]
    assert RailToken.model_validate(body["rail_token"]) == RailToken(
        rail="razorpay", customer_ref="cust_fake000001", token_ref=token, display="Test card"
    )


def test_a_retry_with_the_same_key_makes_one_order(demo: Demo) -> None:
    first, again = demo.start("reg-1"), demo.start("reg-1")

    assert first.json() == again.json()
    assert len(demo.fake.orders) == 1


def test_a_retry_after_a_lost_order_answer_finds_the_order(demo: Demo) -> None:
    demo.fake.times_out_after_creating = True
    assert_problem(demo.start("reg-1"), 503, "RAIL_UNAVAILABLE")

    found = demo.start("reg-1")

    assert found.status_code == 201, found.text
    assert [o["id"] for o in demo.fake.orders] == [found.json()["registration_id"]]


def test_razorpay_refusing_the_order_is_rail_unavailable(demo: Demo) -> None:
    demo.fake.next_status = 400

    assert_problem(demo.start(), 503, "RAIL_UNAVAILABLE")


def test_the_registration_charge_is_not_a_payment(demo: Demo) -> None:
    """Its webhook is accepted and nothing of it is recorded."""
    order_id = demo.start().json()["registration_id"]
    demo.fake.complete_checkout(order_id)
    [charge] = demo.fake.payments[order_id]
    body = event(
        {"rail_payment_id": charge["id"], "amount": {"minor": 100, "currency": "INR"}}
        | {"payment_id": "unused"},
        notes=charge["notes"],
        token_id=charge["token_id"],
    )

    delivered = demo.deliver(body)

    assert delivered.status_code == 200
    with demo.api.store.transaction(demo.tenant_id) as tx:
        assert tx.read_audit_chain()[0] == []
        assert tx.get_rail_event("evt_reg") is None


def test_another_tenant_finds_nothing(demo: Demo) -> None:
    order_id = demo.start().json()["registration_id"]
    other = demo.api.new_tenant()

    assert_problem(demo.api.post(PATH, other), 404, "NOT_FOUND")
    read = demo.api.client.get(f"{PATH}/{order_id}", headers=other)
    assert_problem(read, 404, "NOT_FOUND")


def test_the_decide_key_cant_register_a_card(demo: Demo) -> None:
    agent = {"Authorization": f"Bearer {demo.agent_key}"}

    assert_problem(demo.api.post(PATH, agent), 403, "INSUFFICIENT_SCOPE")


@pytest.mark.parametrize("order_id", ["order_unknown", "not-an-order", "cust_fake000001"])
def test_an_unknown_registration_is_404(demo: Demo, order_id: str) -> None:
    assert_problem(demo.read(order_id), 404, "NOT_FOUND")


def test_an_order_that_isnt_a_registration_is_404(demo: Demo) -> None:
    demo.fake.orders.append(
        {"id": "order_other", "notes": {"agentpay_tenant_id": demo.tenant_id}, "status": "paid"}
    )

    assert_problem(demo.read("order_other"), 404, "NOT_FOUND")


def test_the_status_says_real_card_mode_is_on(demo: Demo) -> None:
    assert demo.api.client.get("/v1/demo/status").json()["real_card"] is True


def test_without_razorpay_there_is_no_real_card_mode(api: Api) -> None:
    tenant_id, _, tenant_key = create_tenant(api.store, "Demo", live=False, clock=api.clock)
    api.tenants.append(tenant_id)
    api.use_settings(make_settings(demo_controls_tenant_id=tenant_id))

    assert api.client.get("/v1/demo/status").json()["real_card"] is False
    refused = api.post(PATH, {"Authorization": f"Bearer {tenant_key}"})
    assert_problem(refused, 404, "NOT_FOUND")


def test_only_a_razorpay_payment_has_a_rail_order(demo: Demo) -> None:
    path = "/v1/demo/payments/pay_unknown/rail-order"

    assert_problem(demo.api.client.get(path, headers=demo.tenant_key), 404, "NOT_FOUND")
