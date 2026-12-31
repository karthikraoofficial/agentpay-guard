"""Plug and play, end to end (#390, PRD #373): a company signs up, opens the emailed sign-in
link, takes the sandbox it was given, and its Agent makes guarded payments with nothing else
set up: one allowed and paid, and one stepped up, approved by the Payer through a Consent
link, then paid. Once through the Python SDK's `guard.pay`, once through the remote MCP
server at /mcp. Both Payments are captured on the mock rail, and when the test ends every
Decision's Audit chain verifies and every Decision replays byte-identical (the `api`
fixture's teardown)."""

import uuid
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from agentpay_guard import Guard, Merchant, Money

from core.debits import run_debit_step
from core.domain.parties import TenantId
from core.domain.payments import PaymentId
from core.reconcile import sweep
from tests.api.conftest import Api
from tests.api.test_debits import SWEEP_AGE
from tests.api.test_signup import bearer, link_token
from tests.conftest import make_settings
from tests.mcp.conftest import payload, remote

WEB = "https://console.example.test"
SHOP = Merchant("m_1", "FreshMart", "5411")
SMALL = Money(1_250_00, "INR")  # allowed by the default pack
LARGE = Money(6_000_00, "INR")  # a step_up: the Payer must approve


class Company:
    """What a new company has after signing up: the Console session and the sandbox's keys,
    which the first session shows once."""

    def __init__(self, api: Api) -> None:
        api.use_settings(make_settings(web_origin=WEB))  # where Consent links point
        self.api = api
        email = f"founder.{uuid.uuid4().hex[:10]}@acme.example"
        signed_up = api.client.post("/v1/console/signup", json={"email": email, "company": "Acme"})
        assert signed_up.status_code == 202, signed_up.text
        session = api.client.post("/v1/console/session", json={"token": link_token(api)})
        assert session.status_code == 200, session.text
        body = session.json()
        self.tenant_id = TenantId(body["tenant_id"])
        api.tenants.append(self.tenant_id)  # verified and replayed when the test ends
        self.keys: dict[str, str] = body["sandbox_keys"]
        self.payer_ref = self.keys["payer_ref"]
        self.tenant = bearer(self.keys["tenant_key"])

    def approve_by_link(self, consent_request_id: str) -> None:
        """The Tenant mints a Consent link and sends it; the Payer opens it and approves."""
        minted = self.api.client.post(
            f"/v1/consent-requests/{consent_request_id}/link",
            headers=self.tenant | {"Idempotency-Key": f"link-{consent_request_id}"},
        )
        assert minted.status_code == 201, minted.text
        base, token = minted.json()["url"].split("#", 1)
        assert base == f"{WEB}/consent"
        link = {"Consent-Link": token}
        shown = self.api.client.get("/v1/consent-link", headers=link)
        assert shown.status_code == 200, shown.text
        approved = self.api.client.post(
            "/v1/consent-link/approve", headers=link | {"Idempotency-Key": "tap-1"}
        )
        assert approved.status_code == 200, approved.text

    def capture(self, *payment_ids: str) -> list[dict[str, Any]]:
        """The worker debits the Payments, the mock rail settles them, and the
        reconciliation sweep hears so: each Payment is captured."""
        api = self.api
        run_debit_step(api.store, api.rail, api.clock)
        for payment_id in payment_ids:
            api.rail.settle(self.tenant_id, PaymentId(payment_id))  # type: ignore[attr-defined]
        api.clock.advance(SWEEP_AGE + timedelta(seconds=1))  # the sweep asks after older ones
        sweep(api.store, api.rail, api.clock, SWEEP_AGE)
        shown = [
            api.client.get(f"/v1/payments/{payment_id}", headers=self.tenant)
            for payment_id in payment_ids
        ]
        assert all(s.status_code == 200 for s in shown), [s.text for s in shown]
        return [s.json() for s in shown]

    def pending_consent(self) -> str:
        listed = self.api.client.get(
            "/v1/consent-requests?status=pending", headers=self.tenant
        ).json()["data"]
        (pending,) = listed
        consent_request_id: str = pending["consent_request_id"]
        return consent_request_id


@pytest.fixture
def company(api: Api) -> Company:
    return Company(api)


def test_a_new_company_pays_through_the_sdk_with_nothing_else_set_up(company: Company) -> None:
    api = company.api
    asked: list[Callable[[], None]] = []

    def wait(seconds: float) -> None:  # the SDK's poll sleep: time passes, the Payer answers
        api.clock.advance(timedelta(seconds=seconds))
        while asked:
            asked.pop()()

    guard = Guard(company.keys["agent_key"], http=api.client, sleep=wait)

    allowed = guard.pay(company.payer_ref, SMALL, SHOP)
    asked.append(lambda: company.approve_by_link(company.pending_consent()))
    stepped_up = guard.pay(company.payer_ref, LARGE, SHOP)

    assert (allowed.status, allowed.outcome) == ("paid", "allow")
    assert (stepped_up.status, stepped_up.outcome) == ("paid", "step_up")
    assert not asked, "the SDK never waited for the Payer"
    assert allowed.payment_id is not None and stepped_up.payment_id is not None
    captured = company.capture(allowed.payment_id, stepped_up.payment_id)
    assert [p["status"] for p in captured] == ["captured", "captured"]
    assert [p["amount"]["minor"] for p in captured] == [SMALL.minor, LARGE.minor]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_a_new_company_pays_through_the_remote_mcp_server(company: Company) -> None:
    def decision(amount: Money, key: str) -> dict[str, Any]:
        return {
            "payer_ref": company.payer_ref,
            "amount": {"minor": amount.minor, "currency": amount.currency},
            "merchant": {"id": SHOP.id, "name": SHOP.name, "mcc": SHOP.mcc},
            "idempotency_key": key,
        }

    async with remote(company.api, company.keys["agent_key"]) as client:
        allowed = payload(await client.call_tool("request_decision", decision(SMALL, "d-1")))
        stepped = payload(await client.call_tool("request_decision", decision(LARGE, "d-2")))
        assert (allowed["outcome"], stepped["outcome"]) == ("allow", "step_up")

        company.approve_by_link(stepped["step_up"]["consent_request_id"])
        approved = payload(
            await client.call_tool("get_decision", {"decision_id": stepped["decision_id"]})
        )
        assert approved["consent"]["status"] == "approved"

        payments = [
            payload(
                await client.call_tool(
                    "create_payment", {"decision_id": d["decision_id"], "idempotency_key": k}
                )
            )
            for d, k in ((allowed, "p-1"), (stepped, "p-2"))
        ]

    captured = company.capture(*(p["payment_id"] for p in payments))
    assert [p["status"] for p in captured] == ["captured", "captured"]
    assert [p["amount"]["minor"] for p in captured] == [SMALL.minor, LARGE.minor]
