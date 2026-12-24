"""The Python SDK against the real app, in process (#380): the same API, store and policy
engine as every other test, reached through `Guard` instead of raw requests."""

from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from agentpay_guard import (
    Guard,
    GuardError,
    KeyTooWideError,
    LineItem,
    Merchant,
    Money,
    WebhookVerificationError,
    verify_webhook,
)

from adapters.memory.rail import MockRail
from api.admin import create_key
from core.domain.parties import AgentId
from core.domain.webhooks import signature
from tests.api.conftest import Api
from tests.api.conftest import api as api
from tests.api.test_payments import Payments, token
from tests.packs import phase_1_packs

REF = "cust-1001"
SHOP = Merchant("m_1", "FreshMart", "5411")
SMALL = Money(1_250_00, "INR")  # allowed
LARGE = Money(6_000_00, "INR")  # a step_up on the phase-1 packs


class World:
    """A Tenant whose Payer has an External ref and whose Mandate can be paid, a Guard on a
    decide-only key, and a record of every request the SDK made."""

    def __init__(self, api: Api, tmp_path: Path, **guard: Any) -> None:
        api.use_packs(phase_1_packs(tmp_path))
        self.api = api
        self.p = Payments(api)
        payer = api.post(
            "/v1/payers",
            self.p.tenant,
            {"display_name": "Ravi", "contact_ref": "tok_9", "external_ref": REF},
        ).json()["payer_id"]
        self.p.create(payer_id=payer, rail_token=token(MockRail.token_that_captures()))
        self.calls: list[tuple[str, str]] = []
        self.responses: list[tuple[str, dict[str, Any]]] = []
        real = api.client.request

        def spy(method: str, url: Any, **kwargs: Any) -> httpx.Response:
            response = real(method, url, **kwargs)
            self.calls.append((method, str(url)))
            if response.headers.get("content-type", "").startswith("application/json"):
                self.responses.append((str(url), response.json()))
            return response

        api.client.request = spy  # type: ignore[method-assign, assignment]
        self.on_wait: Callable[[], None] = lambda: None
        bound = create_key(  # a key for one Agent, so the SDK needn't name it
            api.store,
            api.tenant_of(self.p.tenant),
            frozenset({"decide"}),
            live=False,
            clock=api.clock,
            agent_id=AgentId(self.p.agent_ids[0]),
        )
        assert bound is not None
        self.guard = Guard(
            bound,
            http=api.client,
            sleep=self._sleep,
            **guard,
        )

    def _sleep(self, seconds: float) -> None:
        self.api.clock.advance(timedelta(seconds=seconds))
        self.on_wait()

    def pay(self, amount: Money = SMALL, **kwargs: Any):  # type: ignore[no-untyped-def]
        return self.guard.pay(REF, amount, SHOP, **kwargs)

    def posts(self, path: str) -> int:
        return sum(1 for m, u in self.calls if m == "POST" and u == path)

    def consent_request(self) -> str:
        decisions = [r for u, r in self.responses if u == "/v1/decisions" and r.get("step_up")]
        csr: str = decisions[-1]["step_up"]["consent_request_id"]
        return csr

    def approve_when_asked(self, how: str = "approve") -> None:
        def answer() -> None:
            if how == "approve":
                assert self.p.approve(self.consent_request()).status_code == 200
            elif how == "decline":
                assert self.p.decline(self.consent_request()).status_code == 200
            self.on_wait = lambda: None

        self.on_wait = answer


@pytest.fixture
def world(api: Api, tmp_path: Path) -> World:
    return World(api, tmp_path)


def test_an_allowed_payment_is_paid(world: World) -> None:
    result = world.pay()

    assert (result.status, result.outcome, result.reason_codes) == ("paid", "allow", ())
    assert result.paid and result.payment_id and result.payment_status
    assert world.posts("/v1/payments") == 1


def test_a_step_up_waits_for_the_payer_then_pays(world: World) -> None:
    world.approve_when_asked("approve")

    result = world.pay(LARGE)

    assert (result.status, result.outcome) == ("paid", "step_up")
    assert result.payment_id is not None


def test_a_declined_step_up_is_never_paid(world: World) -> None:
    world.approve_when_asked("decline")

    result = world.pay(LARGE)

    assert (result.status, result.outcome) == ("declined", "step_up")
    assert result.payment_id is None and world.posts("/v1/payments") == 0


def test_an_unanswered_step_up_that_expires_is_never_paid(api: Api, tmp_path: Path) -> None:
    world = World(api, tmp_path, poll_interval=600.0, max_wait=3600.0)

    result = world.pay(LARGE)

    assert (result.status, result.payment_id) == ("expired", None)
    assert world.posts("/v1/payments") == 0


def test_a_wait_that_runs_out_leaves_it_pending_and_resume_finishes_it(
    api: Api, tmp_path: Path
) -> None:
    world = World(api, tmp_path, poll_interval=1.0, max_wait=3.0)

    pending = world.pay(LARGE)
    assert (pending.status, pending.payment_id) == ("pending", None)
    assert world.posts("/v1/payments") == 0

    assert world.p.approve(world.consent_request()).status_code == 200
    done = world.guard.resume(pending.decision_id)

    assert done.status == "paid" and done.decision_id == pending.decision_id


def test_a_block_is_reported_with_its_reasons_and_never_paid(world: World) -> None:
    result = world.pay(Money(900_000_00, "INR"))  # over the Mandate's cap

    assert (result.status, result.outcome) == ("blocked", "block")
    assert result.reason_codes and result.payment_id is None
    assert world.posts("/v1/payments") == 0


def test_retrying_after_a_timeout_never_pays_twice(world: World) -> None:
    real = world.api.client.request
    state = {"lost": False}

    def lose_the_first_payment_answer(method: str, url: Any, **kwargs: Any) -> httpx.Response:
        response = real(method, url, **kwargs)
        if method == "POST" and url == "/v1/payments" and not state["lost"]:
            state["lost"] = True
            raise httpx.ReadTimeout("the answer never arrived")
        return response

    world.api.client.request = lose_the_first_payment_answer  # type: ignore[method-assign, assignment]

    with pytest.raises(httpx.ReadTimeout):
        world.pay(idempotency_key="purchase-1")
    retried = world.pay(idempotency_key="purchase-1")
    again = world.pay(idempotency_key="purchase-1")

    assert retried.status == "paid"
    assert again.payment_id == retried.payment_id
    assert again.decision_id == retried.decision_id
    with world.api.store.transaction(world.api.tenant_of(world.p.tenant)) as tx:
        chain = tx.read_audit_chain()[0]
    assert sum(1 for r in chain if r.kind == "decision") == 1  # one Decision, not three


def test_a_purchase_without_a_key_is_a_new_purchase_each_time(world: World) -> None:
    first, second = world.pay(), world.pay()

    assert first.decision_id != second.decision_id


def test_an_instruction_is_checked_as_an_intent_first(world: World) -> None:
    cart = [LineItem("Milk", 2, Money(300_00, "INR")), LineItem("Rice", 1, Money(650_00, "INR"))]

    result = world.pay(Money(1_250_00, "INR"), instruction="Buy milk and rice", cart=cart)

    assert result.intent_id is not None
    assert world.calls.index(("POST", "/v1/intents")) < world.calls.index(("POST", "/v1/decisions"))
    assert result.status in ("paid", "pending")


def test_a_wider_key_is_refused_before_anything_is_asked(world: World) -> None:
    wide = Guard(
        world.p.consent["Authorization"].removeprefix("Bearer "),
        http=world.api.client,
    )

    with pytest.raises(KeyTooWideError):
        wide.pay(REF, SMALL, SHOP)
    assert world.posts("/v1/decisions") == 0


def test_the_sdk_has_no_way_to_resolve_consent() -> None:
    names = {n for n in dir(Guard) if not n.startswith("_")}

    assert not {n for n in names if "approve" in n or "decline" in n or "consent" in n}


def test_an_api_refusal_raises_with_its_code(world: World) -> None:
    with pytest.raises(GuardError) as refused:
        world.guard.pay("nobody", SMALL, SHOP)

    assert (refused.value.status, refused.value.code) == (404, "MANDATE_NOT_FOUND")


# --- webhook verification -----------------------------------------------------

SECRET = "whsec_test"  # noqa: S105
BODY = b'{"type":"payment.captured","data":{"payment_id":"pay_1"}}'
NOW = 1_800_000_000


def signed(body: bytes = BODY, at: int = NOW, secret: str = SECRET) -> str:
    return signature(secret, at, body)


def test_a_good_signature_returns_the_event() -> None:
    event = verify_webhook(BODY, signed(), SECRET, now=NOW + 10)

    assert event["type"] == "payment.captured"


@pytest.mark.parametrize(
    "header",
    ["", "garbage", "t=abc,v1=00", f"t={NOW}", "v1=00", f"t={NOW},v1=" + "0" * 64],
)
def test_a_malformed_or_wrong_signature_is_refused(header: str) -> None:
    with pytest.raises(WebhookVerificationError):
        verify_webhook(BODY, header, SECRET, now=NOW)


def test_the_wrong_secret_a_tampered_body_and_a_stale_timestamp_are_refused() -> None:
    with pytest.raises(WebhookVerificationError):
        verify_webhook(BODY, signed(secret="other"), SECRET, now=NOW)  # noqa: S106
    with pytest.raises(WebhookVerificationError):
        verify_webhook(BODY.replace(b"pay_1", b"pay_2"), signed(), SECRET, now=NOW)
    with pytest.raises(WebhookVerificationError):
        verify_webhook(BODY, signed(), SECRET, now=NOW + 301)
    assert verify_webhook(BODY, signed(), SECRET, now=NOW + 300)["type"]
    assert verify_webhook(BODY, signed(), SECRET, tolerance=3600, now=NOW + 3000)["type"]


def test_what_the_server_signs_the_sdk_verifies() -> None:
    """The scheme is the server's own (`core.domain.webhooks.signature`), not a copy."""
    header = signature(SECRET, NOW, BODY)

    assert verify_webhook(BODY, header, SECRET, now=NOW)["data"]["payment_id"] == "pay_1"


def test_the_sdk_imports_only_httpx_and_the_standard_library() -> None:
    import ast
    import sys

    allowed = set(sys.stdlib_module_names) | {"httpx", "agentpay_guard"}
    package = Path(__file__).parents[2] / "sdk" / "python" / "agentpay_guard"
    for source in package.glob("*.py"):
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            names = (
                [a.name for a in node.names]
                if isinstance(node, ast.Import)
                else [node.module or ""]
                if isinstance(node, ast.ImportFrom) and node.level == 0
                else []
            )
            for name in names:
                assert name.split(".")[0] in allowed, f"{source.name} imports {name}"
