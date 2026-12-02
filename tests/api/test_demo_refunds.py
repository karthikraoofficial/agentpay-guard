"""The sweep asks Razorpay sooner about the Demo Tenant's pending Refunds (#337), because
Razorpay's refund webhook can be minutes late and a visitor is watching. Against the fake
Razorpay API."""

import asyncio
import contextlib
import json
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from adapters.memory.telemetry import InMemoryTelemetry
from adapters.razorpay.rail import RazorpayRail
from core.domain.refunds import RefundId
from core.ports import TenantId
from core.reconcile import SweepResult, sweep
from core.relay import relay_once
from core.settings import Settings
from tests.adapters.fake_razorpay import FakeRazorpay
from tests.adapters.test_razorpay_rail import KEY_ID, KEY_SECRET
from tests.adapters.test_razorpay_upi import TOKEN
from tests.api.conftest import Api, RecordingSender, tenant_webhooks
from tests.api.test_disputes import DISPUTE_RULES, SECRET
from tests.api.test_rail_webhooks import Webhooks, event
from tests.api.test_razorpay_upi import BOTH, asked
from tests.api.test_refunds import Hooked, inr, refund_event
from tests.api.test_tenant_webhooks import EVERYTHING
from tests.conftest import make_settings
from tests.packs import phase_1_packs, release_test_pack
from workflows.worker import sweep_forever

AGE = timedelta(minutes=10)
SOON = timedelta(seconds=30)
JUST_PAST = timedelta(seconds=31)


@pytest.fixture
def hooked(api: Api, tmp_path: Path) -> Hooked:
    """A Tenant on the mock rail."""
    api.use_packs(release_test_pack(tmp_path, "1.0.1", {"disputes": DISPUTE_RULES}))
    api.use_settings(make_settings(razorpay_webhook_secret=SECRET))
    return Hooked(api)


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


def pending_refund(upi: Webhooks, fake: FakeRazorpay) -> tuple[dict[str, Any], dict[str, Any]]:
    """A captured UPI Payment and its Refund, which Razorpay has accepted but not processed."""
    payment = asked(upi)
    upi.deliver(event(payment, method="upi"))
    fake.refund_status = "pending"
    manage = upi.api.new_key(upi.tenant_id(), {"manage"})
    path = f"/v1/payments/{payment['payment_id']}/refunds"
    refund: dict[str, Any] = upi.api.post(path, manage, {"amount": payment["amount"]}).json()
    assert refund["status"] == "pending"
    fake.requests.clear()  # making the refund reads Razorpay's list too
    return payment, refund


def processed(fake: FakeRazorpay) -> None:
    for made in fake.refunds.values():
        for refund in made:
            refund["status"] = "processed"


def soon(upi: Webhooks, rail: RazorpayRail, demo_tenant: TenantId | None) -> SweepResult:
    return sweep(
        upi.api.store, rail, upi.api.clock, AGE, "razorpay", demo_tenant, demo_refunds_after=SOON
    )


def status(upi: Webhooks, payment: dict[str, Any]) -> str:
    [shown] = upi.payment(payment["payment_id"]).json()["refunds"]
    found: str = shown["status"]
    return found


def forget_rail_answer(upi: Webhooks, refund: dict[str, Any]) -> None:
    """As if the API never heard Razorpay's answer to the refund call."""
    with upi.api.store.transaction(upi.tenant_id()) as tx:
        found = tx.lock_refund(RefundId(refund["refund_id"]))
        assert found is not None
        tx.update_refund(found.model_copy(update={"rail_refund_id": None}))


def asks(fake: FakeRazorpay) -> int:
    return sum(r.method == "GET" and r.url.path.endswith("/refunds") for r in fake.requests)


def records(upi: Webhooks, payment: dict[str, Any]) -> int:
    with upi.api.store.transaction(upi.tenant_id()) as tx:
        found = tx.audit_records_for({payment["decision_id"]}, 1_000_000)
    return sum(r.record.kind == "refund" for r in found)


def test_the_demo_tenants_refund_settles_without_a_webhook(
    upi: Webhooks, rail: RazorpayRail, fake: FakeRazorpay
) -> None:
    payment, _ = pending_refund(upi, fake)
    processed(fake)
    upi.api.clock.advance(JUST_PAST)

    result = soon(upi, rail, upi.tenant_id())

    assert status(upi, payment) == "processed"
    assert (result.checked, result.errors) == (1, 0)


def test_one_younger_than_that_is_not_asked_about(
    upi: Webhooks, rail: RazorpayRail, fake: FakeRazorpay
) -> None:
    payment, _ = pending_refund(upi, fake)
    processed(fake)
    upi.api.clock.advance(SOON - timedelta(seconds=1))

    assert soon(upi, rail, upi.tenant_id()).checked == 0
    assert (status(upi, payment), asks(fake)) == ("pending", 0)


@pytest.mark.parametrize("demo_tenant", [TenantId("tnt_someone_else"), None])
def test_another_tenants_refund_waits_for_the_usual_age(
    upi: Webhooks, rail: RazorpayRail, fake: FakeRazorpay, demo_tenant: TenantId | None
) -> None:
    payment, _ = pending_refund(upi, fake)
    processed(fake)
    upi.api.clock.advance(JUST_PAST)

    soon(upi, rail, demo_tenant)
    assert (status(upi, payment), asks(fake)) == ("pending", 0)

    upi.api.clock.advance(AGE)
    soon(upi, rail, demo_tenant)
    assert status(upi, payment) == "processed"


def test_one_on_the_mock_rail_waits_for_the_usual_age(hooked: Hooked) -> None:
    payment = hooked.captured()
    mock, tenant = hooked.api.rail, hooked.tenant_id()
    mock.hold_refunds()
    refund = hooked.refund(payment["payment_id"], amount=inr(10_000)).json()
    mock.finish_refund(tenant, RefundId(refund["refund_id"]), "processed")
    hooked.api.clock.advance(JUST_PAST)

    sweep(hooked.api.store, mock, hooked.api.clock, AGE, None, tenant, demo_refunds_after=SOON)

    [shown] = hooked.payment(payment["payment_id"], headers=hooked.manage).json()["refunds"]
    assert shown["status"] == "pending"


def test_one_whose_refund_call_went_unanswered_settles_from_razorpays_list(
    upi: Webhooks, rail: RazorpayRail, fake: FakeRazorpay
) -> None:
    """The refund call timed out, but Razorpay made the refund (#343)."""
    payment, refund = pending_refund(upi, fake)
    forget_rail_answer(upi, refund)
    processed(fake)
    upi.api.clock.advance(JUST_PAST)

    result = soon(upi, rail, upi.tenant_id())

    assert status(upi, payment) == "processed"
    assert (result.checked, result.errors) == (1, 0)
    with upi.api.store.transaction(upi.tenant_id()) as tx:
        found = tx.lock_refund(RefundId(refund["refund_id"]))
    assert found is not None and found.rail_refund_id is not None


def test_one_razorpay_never_answered_for_nor_made_is_not_failed_early(
    upi: Webhooks, rail: RazorpayRail, fake: FakeRazorpay
) -> None:
    payment, refund = pending_refund(upi, fake)
    forget_rail_answer(upi, refund)
    fake.refunds.clear()  # Razorpay lists nothing: the ordinary sweep would fail it
    for items in fake.payments.values():
        for paid in items:
            paid["amount_refunded"] = 0
    upi.api.clock.advance(JUST_PAST)

    result = soon(upi, rail, upi.tenant_id())

    assert (result.checked, result.errors) == (1, 0)
    assert (status(upi, payment), asks(fake)) == ("pending", 1)

    upi.api.clock.advance(AGE)
    soon(upi, rail, upi.tenant_id())
    [shown] = upi.payment(payment["payment_id"]).json()["refunds"]
    assert (shown["status"], shown["failure_code"]) == ("failed", "RAIL_REFUND_MISSING")


@pytest.mark.parametrize(("unaccounted", "errors"), [(False, 0), (True, 1)])
def test_an_early_ask_that_finds_nothing_leaves_it_pending(
    upi: Webhooks, rail: RazorpayRail, fake: FakeRazorpay, unaccounted: bool, errors: int
) -> None:
    """An error only when Razorpay's payment says it was refunded all the same (#339)."""
    payment, _ = pending_refund(upi, fake)
    fake.lose_refunds()
    if not unaccounted:
        for items in fake.payments.values():
            for paid in items:
                paid["amount_refunded"] = 0
    upi.api.clock.advance(JUST_PAST)

    result = soon(upi, rail, upi.tenant_id())

    assert (status(upi, payment), asks(fake)) == ("pending", 1)
    assert result.errors == errors


def test_an_early_ask_razorpay_does_not_answer_is_an_error_and_is_tried_again(
    upi: Webhooks, rail: RazorpayRail, fake: FakeRazorpay, monkeypatch: pytest.MonkeyPatch
) -> None:
    payment, _ = pending_refund(upi, fake)
    processed(fake)
    upi.api.clock.advance(JUST_PAST)
    with monkeypatch.context() as patched:

        def down(*_: object) -> None:
            raise TimeoutError

        patched.setattr(rail, "get_refund", down)
        assert soon(upi, rail, upi.tenant_id()).errors == 1
    assert status(upi, payment) == "pending"

    soon(upi, rail, upi.tenant_id())
    assert status(upi, payment) == "processed"


def test_one_past_both_ages_is_asked_about_once(
    upi: Webhooks, rail: RazorpayRail, fake: FakeRazorpay, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, refund = pending_refund(upi, fake)
    upi.api.clock.advance(AGE + SOON)
    asked_about: list[str] = []
    ask = rail.get_refund

    def recorded(*args: Any) -> Any:
        asked_about.append(args[-1])
        return ask(*args)

    monkeypatch.setattr(rail, "get_refund", recorded)

    soon(upi, rail, upi.tenant_id())

    assert asked_about.count(refund["refund_id"]) == 1


def test_a_pending_one_counts_as_unsettled_only_past_the_usual_age(
    upi: Webhooks, rail: RazorpayRail, fake: FakeRazorpay
) -> None:
    upi.api.clock.advance(AGE + SOON)  # other tests' Refunds share the store, all unsettled now
    others = soon(upi, rail, upi.tenant_id()).unsettled_refunds
    pending_refund(upi, fake)
    upi.api.clock.advance(JUST_PAST)
    assert soon(upi, rail, upi.tenant_id()).unsettled_refunds == others

    upi.api.clock.advance(AGE)
    assert soon(upi, rail, upi.tenant_id()).unsettled_refunds == others + 1


def tenant_webhooks_sent(upi: Webhooks, url: str, sender: RecordingSender) -> list[str]:
    hooks = tenant_webhooks(upi.api.store, upi.api.clock, sender)
    relay_once(upi.api.store, upi.api.workflow, upi.api.clock, hooks, limit=EVERYTHING)
    types = [json.loads(body)["type"] for to, body, _ in sender.sent if to == url]
    return [t for t in types if t.startswith("refund.")]


@pytest.mark.parametrize("first", ["webhook", "sweep", "both at once"])
def test_webhook_and_early_ask_settle_it_once_whichever_comes_first(
    upi: Webhooks,
    rail: RazorpayRail,
    fake: FakeRazorpay,
    monkeypatch: pytest.MonkeyPatch,
    first: str,
) -> None:
    url, sender = f"https://hooks.example/{uuid.uuid4().hex}", RecordingSender()
    upi.api.post("/v1/webhook-endpoint", upi.tenant, {"url": url})
    payment, refund = pending_refund(upi, fake)
    processed(fake)
    upi.api.clock.advance(JUST_PAST)
    before = records(upi, payment)

    def webhook() -> None:
        upi.deliver(refund_event(upi, refund, "refund.processed"), "evt_refund")  # type: ignore[arg-type]

    if first == "both at once":
        ask = rail.get_refund

        def asked_meanwhile(*args: Any) -> Any:
            answer = ask(*args)
            webhook()
            return answer

        monkeypatch.setattr(rail, "get_refund", asked_meanwhile)
    if first == "webhook":
        webhook()
    assert soon(upi, rail, upi.tenant_id()).errors == 0
    if first == "sweep":
        webhook()

    assert status(upi, payment) == "processed"
    assert records(upi, payment) == before + 1
    assert tenant_webhooks_sent(upi, url, sender) == ["refund.processed"]


async def _one_pass(upi: Webhooks, rail: RazorpayRail, settings: Settings) -> None:
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(
            sweep_forever(
                upi.api.store, {"razorpay": rail}, upi.api.clock, settings, InMemoryTelemetry()
            ),
            timeout=3,
        )


@pytest.mark.parametrize(("after", "ends"), [(30, "processed"), (300, "pending")])
def test_the_worker_asks_at_the_age_its_settings_name(
    upi: Webhooks, rail: RazorpayRail, fake: FakeRazorpay, after: int, ends: str
) -> None:
    payment, _ = pending_refund(upi, fake)
    processed(fake)
    upi.api.clock.advance(JUST_PAST)
    settings = make_settings(
        **BOTH, demo_controls_tenant_id=upi.tenant_id(), demo_refund_ask_after_seconds=after
    )

    asyncio.run(_one_pass(upi, rail, settings))

    assert status(upi, payment) == ends


# --- A refund Razorpay stops listing, as on 2026-12-01 (#339) ----------------------------


def lost_refund(upi: Webhooks, fake: FakeRazorpay) -> tuple[dict[str, Any], dict[str, Any], Any]:
    """Razorpay made the refund, but we never heard, and its list no longer holds it."""
    payment, refund = pending_refund(upi, fake)
    forget_rail_answer(upi, refund)
    return payment, refund, fake.lose_refunds()


@pytest.mark.parametrize("days", [0, 2])
def test_one_the_payment_says_was_refunded_is_never_failed_as_missing(
    upi: Webhooks, rail: RazorpayRail, fake: FakeRazorpay, days: int
) -> None:
    payment, _, _ = lost_refund(upi, fake)
    upi.api.clock.advance(AGE + SOON + timedelta(days=days))

    result = soon(upi, rail, None)

    assert status(upi, payment) == "pending"
    assert result.errors >= 1  # other tests' Refunds share the store
    manage = upi.api.new_key(upi.tenant_id(), {"manage"})
    path = f"/v1/payments/{payment['payment_id']}/refunds"
    again = upi.api.post(path, manage, {"amount": payment["amount"]})
    assert (again.status_code, again.json()["code"]) == (409, "REFUND_EXCEEDS_CAPTURED")


@pytest.mark.parametrize("by", ["webhook", "list"])
def test_it_settles_when_razorpay_shows_it_again(
    upi: Webhooks, rail: RazorpayRail, fake: FakeRazorpay, by: str
) -> None:
    payment, refund, lost = lost_refund(upi, fake)
    upi.api.clock.advance(AGE + SOON)
    soon(upi, rail, None)

    if by == "webhook":
        upi.deliver(refund_event(upi, refund, "refund.processed"), "evt_refund")  # type: ignore[arg-type]
    else:
        fake.refunds = lost
        processed(fake)
        soon(upi, rail, None)

    assert status(upi, payment) == "processed"


def test_one_razorpay_never_made_is_still_failed_as_missing(
    upi: Webhooks, rail: RazorpayRail, fake: FakeRazorpay
) -> None:
    payment, _, _ = lost_refund(upi, fake)
    for items in fake.payments.values():
        for paid in items:
            paid["amount_refunded"] = 0
    upi.api.clock.advance(AGE + SOON)

    soon(upi, rail, None)

    [shown] = upi.payment(payment["payment_id"]).json()["refunds"]
    assert (shown["status"], shown["failure_code"]) == ("failed", "RAIL_REFUND_MISSING")
