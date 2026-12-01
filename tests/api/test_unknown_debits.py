"""A card debit whose outcome is unknown (#331): it is never sent twice, and the Payment is
never failed on a guess. Against the fake Razorpay API."""

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from adapters.razorpay.rail import RazorpayRail
from core.debits import run_debit_step
from core.ports import RailUnavailable
from core.reconcile import SweepResult, sweep
from tests.adapters.fake_razorpay import NOTICE_SECONDS, DebitFault, FakeRazorpay
from tests.adapters.test_razorpay_rail import KEY_ID, KEY_SECRET, TOKEN
from tests.api.conftest import Api
from tests.api.test_rail_webhooks import SECRET, Webhooks, event
from tests.conftest import make_settings
from tests.packs import phase_1_packs

NOTICE = timedelta(seconds=NOTICE_SECONDS)
AGE = timedelta(minutes=10)
UNKNOWN: list[DebitFault] = ["500 attempted", "500 silent", "timeout silent", "made but hidden"]
NEVER_SENT: list[DebitFault] = ["rate limited", "not connected"]
STOPS = ["revoked", "disabled", "expired"]


@pytest.fixture
def fake(api: Api) -> FakeRazorpay:
    return FakeRazorpay(tokens={TOKEN.token_ref}, now=int(api.clock.now().timestamp()))


@pytest.fixture
def rail(fake: FakeRazorpay) -> RazorpayRail:
    return RazorpayRail(KEY_ID, SecretStr(KEY_SECRET), transport=fake.transport())


@pytest.fixture
def cards(api: Api, tmp_path: Path, rail: RazorpayRail) -> Webhooks:
    api.use_packs(phase_1_packs(tmp_path))
    settings = make_settings(
        rails=("mock", "razorpay"),
        razorpay_key_id=KEY_ID,
        razorpay_key_secret=KEY_SECRET,
        razorpay_webhook_secret=SECRET,
    )
    api.use_rails(settings, {"mock": api.rail, "razorpay": rail})
    return Webhooks(api, rail_token=TOKEN)


def due(cards: Webhooks, fake: FakeRazorpay, fault: DebitFault | None) -> dict[str, Any]:
    """A Payment whose notice period is over, and how its debit will go."""
    payment: dict[str, Any] = cards.pay(cards.allow()["decision_id"]).json()
    assert payment["rail"] == "razorpay"
    later(cards, fake, NOTICE + timedelta(seconds=60))
    fake.debit_goes_wrong = fault
    return payment


def later(cards: Webhooks, fake: FakeRazorpay, by: timedelta) -> None:
    cards.api.clock.advance(by)
    fake.now += int(by.total_seconds())


def step(cards: Webhooks, rail: RazorpayRail) -> None:
    run_debit_step(cards.api.store, rail, cards.api.clock, None, "razorpay")


def swept(cards: Webhooks, rail: RazorpayRail) -> SweepResult:
    return sweep(cards.api.store, rail, cards.api.clock, AGE, "razorpay")


def a_pass(cards: Webhooks, rail: RazorpayRail) -> None:
    """One pass of the worker."""
    step(cards, rail)
    swept(cards, rail)


def status(cards: Webhooks, payment: dict[str, Any]) -> tuple[str, str | None]:
    body = cards.payment(payment["payment_id"]).json()
    return body["status"], body["failure_code"]


def sent(fake: FakeRazorpay) -> int:
    return sum(r.url.path.endswith("/payments/create/recurring") for r in fake.requests)


def stop(cards: Webhooks, fake: FakeRazorpay, how: str) -> str:
    """End what let the debit be made; returns the Reason code a stopped debit gets."""
    api = cards.api
    if how == "revoked":
        path = f"/v1/mandates/{cards.mandate_id}/revoke"
        assert api.post(path, cards.tenant, {"revoked_by": "payer"}).is_success
        return "MANDATE_REVOKED"
    if how == "disabled":
        assert api.post(f"/v1/agents/{cards.agent_ids[0]}/disable", cards.tenant).is_success
        return "AGENT_DISABLED"
    later(cards, fake, timedelta(days=4000))
    return "MANDATE_EXPIRED"


def voids(cards: Webhooks, payment: dict[str, Any]) -> int:
    with cards.api.store.transaction(cards.tenant_id()) as tx:
        return int(tx.get_void(payment["decision_id"]) is not None)


def spent(cards: Webhooks, payment: dict[str, Any]) -> int:
    start, end = cards.api.clock.now() - timedelta(days=60), cards.api.clock.now()
    with cards.api.store.transaction(cards.tenant_id()) as tx:
        found = tx.get_payment(payment["payment_id"])
        assert found is not None
        return tx.allowed_spend(found.mandate_id, start, end)


@pytest.mark.parametrize("fault", UNKNOWN)
def test_it_is_never_sent_twice(
    cards: Webhooks, rail: RazorpayRail, fake: FakeRazorpay, fault: DebitFault
) -> None:
    payment = due(cards, fake, fault)

    for _ in range(3):
        a_pass(cards, rail)
        later(cards, fake, AGE)
    fresh = RazorpayRail(KEY_ID, SecretStr(KEY_SECRET), transport=fake.transport())
    a_pass(cards, fresh)  # as after a worker restart

    assert sent(fake) == 1
    assert status(cards, payment) == ("scheduled", None)


@pytest.mark.parametrize("how", STOPS)
@pytest.mark.parametrize("fault", UNKNOWN)
def test_the_mandate_or_agent_ending_never_fails_it_on_a_guess(
    cards: Webhooks, rail: RazorpayRail, fake: FakeRazorpay, fault: DebitFault, how: str
) -> None:
    payment = due(cards, fake, fault)
    a_pass(cards, rail)

    stop(cards, fake, how)
    for _ in range(2):
        a_pass(cards, rail)
        later(cards, fake, AGE)

    assert status(cards, payment) == ("scheduled", None)
    assert (sent(fake), voids(cards, payment)) == (1, 0)


@pytest.mark.parametrize("how", STOPS)
@pytest.mark.parametrize("ends", ["captured", "failed"])
def test_it_ends_as_razorpays_list_says_even_after_the_mandate_or_agent_ended(
    cards: Webhooks, rail: RazorpayRail, fake: FakeRazorpay, how: str, ends: str
) -> None:
    payment = due(cards, fake, "made but hidden")
    a_pass(cards, rail)
    stop(cards, fake, how)

    fake.reveal()
    fake.settle(payment["payment_id"], ends, "BAD_REQUEST_ERROR" if ends == "failed" else None)
    later(cards, fake, AGE)
    a_pass(cards, rail)

    assert status(cards, payment)[0] == ends
    assert (sent(fake), voids(cards, payment)) == (1, int(ends == "failed"))


@pytest.mark.parametrize("kind", ["payment.captured", "payment.failed"])
@pytest.mark.parametrize("fault", UNKNOWN)
def test_it_ends_as_a_webhook_says(
    cards: Webhooks, rail: RazorpayRail, fake: FakeRazorpay, fault: DebitFault, kind: str
) -> None:
    payment = due(cards, fake, fault)
    a_pass(cards, rail)

    cards.deliver(event({**payment, "rail_payment_id": "pay_late"}, kind))

    assert status(cards, payment)[0] == kind.removeprefix("payment.")


def test_a_failed_notice_read_later_does_not_fail_it(
    cards: Webhooks, rail: RazorpayRail, fake: FakeRazorpay
) -> None:
    payment = due(cards, fake, "made but hidden")
    a_pass(cards, rail)
    fake.orders[-1]["notification"]["status"] = "failed"  # with attempts still 0

    a_pass(cards, rail)
    later(cards, fake, AGE)
    a_pass(cards, rail)

    assert status(cards, payment) == ("scheduled", None)


def test_an_unreadable_answer_is_settled_from_razorpays_list(
    cards: Webhooks, rail: RazorpayRail, fake: FakeRazorpay
) -> None:
    payment = due(cards, fake, "answer unreadable")

    step(cards, rail)
    assert cards.payment(payment["payment_id"]).json()["rail_payment_id"] is None
    a_pass(cards, rail)
    paid = fake.settle(payment["payment_id"])
    a_pass(cards, rail)

    assert status(cards, payment) == ("captured", None)
    assert cards.payment(payment["payment_id"]).json()["rail_payment_id"] == paid
    assert sent(fake) == 1


@pytest.mark.parametrize("by", ["this worker", "an older worker"])
def test_a_debit_razorpay_answered_for_and_then_lost_is_not_failed_on_a_guess(
    cards: Webhooks, rail: RazorpayRail, fake: FakeRazorpay, by: str
) -> None:
    payment = due(cards, fake, None)
    step(cards, rail)
    paid = cards.payment(payment["payment_id"]).json()["rail_payment_id"]
    assert paid is not None
    with cards.api.store.transaction(cards.tenant_id()) as tx:
        found = tx.get_payment(payment["payment_id"])
    assert found is not None and not found.debit_unknown  # the rail has answered
    if by == "an older worker":  # which kept no record of its own
        with cards.api.store.transaction(cards.tenant_id()) as tx:
            tx.update_payment(found.model_copy(update={"debit_sent_at": None}))
    fake.payments.clear()  # as Razorpay lost a refund (#339), and its notice reads failed
    fake.orders[-1].update(attempts=0, status="created")
    fake.orders[-1]["notification"]["status"] = "failed"
    later(cards, fake, AGE + timedelta(seconds=1))

    a_pass(cards, rail)
    assert status(cards, payment) == ("scheduled", None)

    cards.deliver(event({**payment, "rail_payment_id": paid}))
    assert status(cards, payment) == ("captured", None)


def test_it_still_counts_in_spent_this_month_and_as_unsettled(
    cards: Webhooks, rail: RazorpayRail, fake: FakeRazorpay
) -> None:
    payment = due(cards, fake, "500 attempted")
    step(cards, rail)
    later(cards, fake, AGE + timedelta(seconds=1))

    now = cards.api.clock.now()
    unsettled = cards.api.store.scheduled_payments(now - AGE, now, "razorpay")  # what it counts
    assert (cards.tenant_id(), payment["payment_id"]) in unsettled
    assert swept(cards, rail).unsettled_payments == len(unsettled)
    assert spent(cards, payment) == payment["amount"]["minor"]


@pytest.mark.parametrize("fault", NEVER_SENT)
def test_one_that_was_certainly_never_made_is_tried_again(
    cards: Webhooks, rail: RazorpayRail, fake: FakeRazorpay, fault: DebitFault
) -> None:
    payment = due(cards, fake, fault)

    a_pass(cards, rail)
    a_pass(cards, rail)
    fake.settle(payment["payment_id"])
    a_pass(cards, rail)

    assert status(cards, payment) == ("captured", None)
    assert sent(fake) == 2


@pytest.mark.parametrize("how", STOPS)
@pytest.mark.parametrize("fault", [*NEVER_SENT, None])
def test_one_never_made_is_still_stopped(
    cards: Webhooks, rail: RazorpayRail, fake: FakeRazorpay, fault: DebitFault | None, how: str
) -> None:
    payment = due(cards, fake, fault)
    if fault is not None:
        a_pass(cards, rail)
    made = sent(fake)

    code = stop(cards, fake, how)
    a_pass(cards, rail)

    assert status(cards, payment) == ("failed", code)
    assert (sent(fake), voids(cards, payment)) == (made, 1)


def test_a_lookup_that_fails_before_the_debit_does_not_make_it_unknown(
    cards: Webhooks, rail: RazorpayRail, fake: FakeRazorpay, monkeypatch: pytest.MonkeyPatch
) -> None:
    payment = due(cards, fake, None)
    real = rail._api.get

    def down(path: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        if path.startswith("/customers/"):  # the last lookup before the debit
            raise RailUnavailable("fake: lookup failed")
        return real(path, params)

    with monkeypatch.context() as patched:
        patched.setattr(rail._api, "get", down)
        a_pass(cards, rail)
    assert sent(fake) == 0

    a_pass(cards, rail)
    fake.settle(payment["payment_id"])
    a_pass(cards, rail)

    assert status(cards, payment) == ("captured", None)
    assert sent(fake) == 1


def test_not_yet_is_tried_again_and_a_clear_refusal_fails_it(
    cards: Webhooks, rail: RazorpayRail, fake: FakeRazorpay
) -> None:
    payment = due(cards, fake, None)
    fake.notice_delivered = False
    a_pass(cards, rail)
    assert status(cards, payment) == ("scheduled", None)

    fake.notice_delivered, fake.refuse_debits = True, True
    a_pass(cards, rail)

    assert status(cards, payment) == ("failed", "BAD_REQUEST_ERROR")
    assert (sent(fake), voids(cards, payment)) == (2, 1)


def test_a_missing_order_is_not_taken_for_a_debit_never_made(
    cards: Webhooks, rail: RazorpayRail, fake: FakeRazorpay
) -> None:
    payment = due(cards, fake, None)
    stop(cards, fake, "revoked")
    fake.receipts_listed = False

    a_pass(cards, rail)
    assert status(cards, payment) == ("scheduled", None)

    fake.receipts_listed = True
    a_pass(cards, rail)
    assert status(cards, payment) == ("failed", "MANDATE_REVOKED")


@pytest.mark.parametrize("how", ["revoked", "disabled"])
def test_a_stop_during_the_lookups_before_the_debit_still_stops_it(
    cards: Webhooks,
    rail: RazorpayRail,
    fake: FakeRazorpay,
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    payment = due(cards, fake, None)
    real, codes = rail._api.get, []

    def get(path: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        if path.startswith("/customers/") and not codes:  # the last lookup before the debit
            codes.append(stop(cards, fake, how))
        return real(path, params)

    monkeypatch.setattr(rail._api, "get", get)
    step(cards, rail)
    assert sent(fake) == 0
    step(cards, rail)

    assert status(cards, payment) == ("failed", codes[0])


def test_two_workers_at_once_send_it_once(
    cards: Webhooks, rail: RazorpayRail, fake: FakeRazorpay, monkeypatch: pytest.MonkeyPatch
) -> None:
    payment = due(cards, fake, None)
    real, entered = rail._api.get, []

    def get(path: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        if path.startswith("/customers/") and not entered:
            entered.append(True)
            step(cards, rail)  # another worker does its whole step here
        return real(path, params)

    monkeypatch.setattr(rail._api, "get", get)
    step(cards, rail)

    assert sent(fake) == 1
    fake.settle(payment["payment_id"])
    later(cards, fake, AGE)
    swept(cards, rail)
    assert status(cards, payment) == ("captured", None)


def test_a_worker_never_sends_what_another_sent_with_no_answer(
    cards: Webhooks, rail: RazorpayRail, fake: FakeRazorpay, monkeypatch: pytest.MonkeyPatch
) -> None:
    payment = due(cards, fake, "timeout silent")  # the other worker's debit
    real, entered = rail._api.get, []

    def get(path: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        if path.startswith("/customers/") and not entered:
            entered.append(True)
            step(cards, rail)
        return real(path, params)

    monkeypatch.setattr(rail._api, "get", get)
    step(cards, rail)

    assert sent(fake) == 1
    assert status(cards, payment) == ("scheduled", None)


@pytest.mark.parametrize("fault", UNKNOWN)
def test_once_unknown_the_step_only_looks(
    cards: Webhooks, rail: RazorpayRail, fake: FakeRazorpay, fault: DebitFault
) -> None:
    due(cards, fake, fault)
    step(cards, rail)
    fake.requests.clear()

    step(cards, rail)

    assert fake.requests
    assert {r.method for r in fake.requests} == {"GET"}
    assert not [r for r in fake.requests if "/customers/" in r.url.path]


@pytest.mark.parametrize("how", STOPS)
def test_one_attempted_before_the_guard_kept_its_own_record_is_never_failed_on_a_guess(
    cards: Webhooks, rail: RazorpayRail, fake: FakeRazorpay, how: str
) -> None:
    payment = due(cards, fake, None)
    fake.orders[-1].update(attempts=1, status="attempted")  # by an older worker
    stop(cards, fake, how)

    a_pass(cards, rail)

    assert status(cards, payment) == ("scheduled", None)
    assert (sent(fake), voids(cards, payment)) == (0, 0)
