"""An operator fails a card debit whose outcome is unknown (#345): only after 72 hours,
only when the operator's own lookup on the rail answers and shows no payment, and through
the same transition every rail report uses. Against the fake Razorpay API, on both stores."""

# ruff: noqa: F811  (the fixtures imported from test_unknown_debits, used as arguments)

import logging
from datetime import timedelta
from typing import Any

import pytest

from adapters.razorpay.rail import RazorpayRail
from api.admin import NOT_FOUND, fail_unknown_debit_command
from core.audit_inspection import verify_tenant_chain
from core.domain.payments import PaymentId
from core.ports import PaymentRail, RailUnavailable
from core.unknown_debits import (
    MIN_AGE,
    OPERATOR_FAILED_UNKNOWN_DEBIT,
    UnknownDebitOutcome,
    fail_unknown_debit,
)
from tests.adapters.fake_razorpay import FakeRazorpay
from tests.api.test_rail_webhooks import Webhooks, event
from tests.api.test_unknown_debits import (  # noqa: F401 (fixtures)
    cards,
    due,
    fake,
    later,
    rail,
    spent,
    status,
    step,
    swept,
    voids,
)

REASON = "Razorpay support confirmed no payment for order 123 (ticket 456)"


def unknown(cards: Webhooks, rail: RazorpayRail, fake: FakeRazorpay) -> dict[str, Any]:
    """A Payment whose card debit was sent and never answered for."""
    payment = due(cards, fake, "500 attempted")
    step(cards, rail)
    with cards.api.store.transaction(cards.tenant_id()) as tx:
        found = tx.get_payment(PaymentId(payment["payment_id"]))
    assert found is not None and found.debit_unknown
    return payment


def settle(
    cards: Webhooks,
    rail: PaymentRail,
    payment: dict[str, Any],
    reason: str = REASON,
    payment_id: str | None = None,
) -> UnknownDebitOutcome:
    return fail_unknown_debit(
        cards.api.store,
        {"razorpay": rail},
        cards.tenant_id(),
        PaymentId(payment_id or payment["payment_id"]),
        reason,
        cards.api.clock,
    )


def failed_events(cards: Webhooks, payment: dict[str, Any]) -> int:
    events = cards.api.store.undelivered(100_000, event_types={"payment.failed"})
    return sum(e.payload["payment_id"] == payment["payment_id"] for e in events)


def unchanged(cards: Webhooks, payment: dict[str, Any], records: int) -> None:
    assert status(cards, payment) == ("scheduled", None)
    assert voids(cards, payment) == 0
    assert spent(cards, payment) == payment["amount"]["minor"]
    assert len(cards.chain()) == records
    assert failed_events(cards, payment) == 0


def test_after_72_hours_with_no_payment_at_the_rail_it_is_failed(
    cards: Webhooks, rail: RazorpayRail, fake: FakeRazorpay, caplog: pytest.LogCaptureFixture
) -> None:
    payment = unknown(cards, rail, fake)
    later(cards, fake, MIN_AGE)

    with caplog.at_level(logging.DEBUG):
        outcome = settle(cards, rail, payment)

    assert outcome.refusal is None, outcome.message
    assert status(cards, payment) == ("failed", OPERATOR_FAILED_UNKNOWN_DEBIT)
    assert voids(cards, payment) == 1
    assert spent(cards, payment) == 0
    assert failed_events(cards, payment) == 1
    [record] = [r for r in cards.chain() if r.kind == "payment" and r.payment.status == "failed"]
    assert record.payment.operator_reason == REASON
    assert record.payment.failure_code == OPERATOR_FAILED_UNKNOWN_DEBIT
    with cards.api.store.transaction(cards.tenant_id()) as tx:
        assert verify_tenant_chain(tx).clean
    assert REASON not in caplog.text


def test_other_payment_records_keep_their_exact_bytes(
    cards: Webhooks, rail: RazorpayRail, fake: FakeRazorpay
) -> None:
    unknown(cards, rail, fake)

    with cards.api.store.transaction(cards.tenant_id()) as tx:
        rows, _ = tx.read_audit_chain()
    assert [r for r in rows if r.kind == "payment"]
    assert all(b"operator_reason" not in r.body for r in rows)


def test_a_second_run_is_a_harmless_refusal(
    cards: Webhooks, rail: RazorpayRail, fake: FakeRazorpay
) -> None:
    payment = unknown(cards, rail, fake)
    later(cards, fake, MIN_AGE)
    assert settle(cards, rail, payment).refusal is None
    records = len(cards.chain())

    again = settle(cards, rail, payment)

    assert again.refusal == "already_settled"
    assert "already" in again.message
    assert len(cards.chain()) == records
    assert failed_events(cards, payment) == 1


def test_a_payment_not_found_for_the_tenant_is_refused(
    cards: Webhooks, rail: RazorpayRail, fake: FakeRazorpay
) -> None:
    payment = unknown(cards, rail, fake)
    later(cards, fake, MIN_AGE)
    records = len(cards.chain())

    outcome = settle(cards, rail, payment, payment_id="pay_nobody")

    assert outcome.refusal == "not_found"
    unchanged(cards, payment, records)


def test_one_whose_debit_was_never_sent_is_refused(
    cards: Webhooks, rail: RazorpayRail, fake: FakeRazorpay
) -> None:
    payment = due(cards, fake, None)  # its notice is over, but no debit was sent
    later(cards, fake, MIN_AGE)
    records = len(cards.chain())

    outcome = settle(cards, rail, payment)

    assert outcome.refusal == "not_unknown"
    unchanged(cards, payment, records)


def test_one_under_72_hours_is_refused(
    cards: Webhooks, rail: RazorpayRail, fake: FakeRazorpay
) -> None:
    payment = unknown(cards, rail, fake)
    later(cards, fake, MIN_AGE - timedelta(seconds=1))
    records = len(cards.chain())

    outcome = settle(cards, rail, payment)

    assert outcome.refusal == "too_young"
    assert "72" in outcome.message
    unchanged(cards, payment, records)


@pytest.mark.parametrize("shown", ["in flight", "captured", "failed"])
def test_one_the_rail_shows_a_payment_for_is_refused(
    cards: Webhooks, rail: RazorpayRail, fake: FakeRazorpay, shown: str
) -> None:
    payment = due(cards, fake, "made but hidden")
    step(cards, rail)
    later(cards, fake, MIN_AGE)
    fake.reveal()
    if shown != "in flight":
        fake.settle(
            payment["payment_id"], shown, "BAD_REQUEST_ERROR" if shown == "failed" else None
        )
    records = len(cards.chain())

    outcome = settle(cards, rail, payment)

    assert outcome.refusal == "rail_shows_payment"
    unchanged(cards, payment, records)


def test_a_rail_lookup_that_fails_is_refused(
    cards: Webhooks,
    rail: RazorpayRail,
    fake: FakeRazorpay,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payment = unknown(cards, rail, fake)
    later(cards, fake, MIN_AGE)
    records = len(cards.chain())

    def down(path: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        raise RailUnavailable("fake: Razorpay is down")

    monkeypatch.setattr(rail._api, "get", down)
    outcome = settle(cards, rail, payment)

    assert outcome.refusal == "rail_lookup_failed"
    unchanged(cards, payment, records)


def test_a_rail_that_lost_the_order_is_refused(
    cards: Webhooks, rail: RazorpayRail, fake: FakeRazorpay
) -> None:
    payment = unknown(cards, rail, fake)
    later(cards, fake, MIN_AGE)
    fake.receipts_listed = False
    records = len(cards.chain())

    outcome = settle(cards, rail, payment)

    assert outcome.refusal == "rail_lookup_failed"
    unchanged(cards, payment, records)


def test_a_rail_this_deployment_does_not_reach_is_refused(
    cards: Webhooks, rail: RazorpayRail, fake: FakeRazorpay
) -> None:
    payment = unknown(cards, rail, fake)
    later(cards, fake, MIN_AGE)
    records = len(cards.chain())

    outcome = fail_unknown_debit(
        cards.api.store,
        {},
        cards.tenant_id(),
        PaymentId(payment["payment_id"]),
        REASON,
        cards.api.clock,
    )

    assert outcome.refusal == "rail_lookup_failed"
    unchanged(cards, payment, records)


@pytest.mark.parametrize("reason", ["", "   "])
def test_a_reason_is_required(
    cards: Webhooks, rail: RazorpayRail, fake: FakeRazorpay, reason: str
) -> None:
    payment = unknown(cards, rail, fake)
    later(cards, fake, MIN_AGE)

    with pytest.raises(ValueError, match="reason"):
        settle(cards, rail, payment, reason=reason)


def test_a_capture_the_rail_reports_afterwards_leaves_it_failed_and_is_alerted(
    cards: Webhooks, rail: RazorpayRail, fake: FakeRazorpay
) -> None:
    payment = unknown(cards, rail, fake)
    later(cards, fake, MIN_AGE)
    assert settle(cards, rail, payment).refusal is None
    before = swept(cards, rail).late_captures

    cards.deliver(event({**payment, "rail_payment_id": "pay_late"}, "payment.captured"))

    assert status(cards, payment) == ("failed", OPERATOR_FAILED_UNKNOWN_DEBIT)
    assert swept(cards, rail).late_captures == before + 1


def test_the_command_prints_why_and_exits_by_outcome(
    cards: Webhooks, rail: RazorpayRail, fake: FakeRazorpay
) -> None:
    payment = unknown(cards, rail, fake)
    lines: list[str] = []

    def run(payment_id: str) -> int:
        return fail_unknown_debit_command(
            cards.api.store,
            {"razorpay": rail},
            cards.tenant_id(),
            payment_id,
            REASON,
            cards.api.clock,
            lines.append,
        )

    assert run(payment["payment_id"]) == 1  # too young
    assert run("pay_nobody") == NOT_FOUND
    later(cards, fake, MIN_AGE)
    assert run(payment["payment_id"]) == 0
    assert run(payment["payment_id"]) == 1  # already settled
    assert len(lines) == 4
    assert all(REASON not in line for line in lines)
    assert OPERATOR_FAILED_UNKNOWN_DEBIT in lines[2]
