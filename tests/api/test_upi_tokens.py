"""Real UPI mode's demo endpoint (#304): the one-time UPI Rail token a run's Mandate takes,
for the Demo Tenant only. Against the fake Razorpay API."""

import httpx

from api.admin import create_tenant
from tests.api.conftest import Api
from tests.api.test_card_registrations import Demo, demo  # noqa: F401  (the fixture)
from tests.api.test_tenants_payers_agents import assert_problem
from tests.conftest import make_settings

PATH = "/v1/demo/upi-tokens"


def make(demo: Demo, key: str) -> httpx.Response:  # noqa: F811
    response: httpx.Response = demo.api.client.post(
        PATH, headers=demo.tenant_key | {"Idempotency-Key": key}
    )
    return response


def test_it_answers_the_razorpay_rail_token_a_upi_mandate_takes(demo: Demo) -> None:  # noqa: F811
    made = make(demo, "upi-1")

    assert made.status_code == 201, made.text
    assert made.json() == {
        "rail_token": {
            "rail": "razorpay",
            "customer_ref": "cust_fake000001",
            "token_ref": "upi_once",
            "display": "UPI",
            "instrument_kind": "upi_once",
        }
    }


def test_a_retry_with_the_same_key_asks_razorpay_once(demo: Demo) -> None:  # noqa: F811
    first, again = make(demo, "upi-1"), make(demo, "upi-1")

    assert first.json() == again.json()
    assert len(demo.fake.requests) == 1


def test_razorpay_refusing_the_customer_is_rail_unavailable(demo: Demo) -> None:  # noqa: F811
    demo.fake.next_status = 400
    assert_problem(make(demo, "upi-1"), 503, "RAIL_UNAVAILABLE")

    assert make(demo, "upi-1").status_code == 201  # nothing was kept of the first try


def test_another_tenant_gets_none(demo: Demo) -> None:  # noqa: F811
    assert_problem(demo.api.post(PATH, demo.api.new_tenant()), 404, "NOT_FOUND")


def test_the_decide_key_cant_make_one(demo: Demo) -> None:  # noqa: F811
    agent = {"Authorization": f"Bearer {demo.agent_key}"}

    assert_problem(demo.api.post(PATH, agent), 403, "INSUFFICIENT_SCOPE")


def test_the_status_says_real_upi_mode_is_on(demo: Demo) -> None:  # noqa: F811
    assert demo.api.client.get("/v1/demo/status").json()["real_upi"] is True


def test_without_razorpay_there_is_no_real_upi_mode(api: Api) -> None:
    tenant_id, _, tenant_key = create_tenant(api.store, "Demo", live=False, clock=api.clock)
    api.tenants.append(tenant_id)
    api.use_settings(make_settings(demo_controls_tenant_id=tenant_id))

    assert api.client.get("/v1/demo/status").json()["real_upi"] is False
    refused = api.post(PATH, {"Authorization": f"Bearer {tenant_key}"})
    assert_problem(refused, 404, "NOT_FOUND")
