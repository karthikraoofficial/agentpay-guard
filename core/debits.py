"""The debit step: debit the card for each Payment whose Pre-debit notice period has ended
(ADR-0017). The worker runs it before each reconciliation sweep, in one process: the rail
never debits one Payment twice when asked one after another.

Just before the debit it checks again that the Mandate is active and the Agent enabled,
as a payment does. If either no longer holds, the Payment fails with that Reason code and
its Decision is Voided, so a Revocation during the notice period stops the debit. The one
exception is a debit the rail already made whose answer was lost: the rail is asked first,
and a Payment whose money moved is never failed. The rail call is outside any
transaction; its answer goes through `apply_charge`, the same transition a rail webhook
uses. A rail error is logged and the Payment tried again next time.

Just before the debit is sent, the Guard saves that it is about to send it
(`debit_sent_at`), under the Mandate's lock and after checking once more, so no two
workers send one debit and a stop that lands during the lookups still counts (#331). The
record is taken back only when the rail certainly made no debit. Otherwise the outcome is
unknown until the rail shows a payment: the step only looks, and never sends another or
fails the Payment, even once its Mandate or Agent no longer allows it.

For the configured Demo Tenant only, a Demo control can end a Payment's notice period
early (ADR-0032): the Payment is then due now, and goes through the same step.
"""

import logging
from dataclasses import dataclass
from datetime import datetime

from core.charges import apply_charge
from core.demo_controls import control_for
from core.domain.decisions import decision_time
from core.domain.demo_controls import ends
from core.domain.payments import Payment, PaymentId, PaymentRefusal, debit_refusal
from core.domain.rails import RailName, RailToken
from core.ports import (
    Clock,
    DebitNotMade,
    IdempotencyKey,
    PaymentRail,
    RailCharge,
    TenantId,
    TenantTransaction,
)
from core.reconcile import SweepStore

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class DebitResult:
    checked: int
    errors: int


@dataclass(frozen=True)
class _Due:
    payment: Payment
    rail_token: RailToken
    stop: PaymentRefusal | None  # why the debit may no longer be made, if it may not


def run_debit_step(
    store: SweepStore,
    rail: PaymentRail,
    clock: Clock,
    demo_tenant: TenantId | None = None,
    on_rail: RailName | None = None,
) -> DebitResult:
    """`demo_tenant` is `AGENTPAY_DEMO_CONTROLS_TENANT_ID`: only its Payments' notice
    periods can be ended by a Demo control, and only on the mock rail (ADR-0033).
    `on_rail` limits the step to Payments on that rail, which `rail` must be."""
    due = store.due_debits(decision_time(clock.now()), on_rail)
    if demo_tenant is not None and on_rail in (None, "mock"):
        listed = set(due)
        ended = store.notice_ended_by_control(demo_tenant)
        due += [(demo_tenant, p) for p in ended if (demo_tenant, p) not in listed]
    errors = 0
    for tenant_id, payment_id in due:
        try:
            _debit_one(store, rail, clock, tenant_id, payment_id, demo_tenant)
        except Exception as exc:  # one Payment's trouble never stops the step
            errors += 1
            log.error("debit of Payment %s failed: %r", payment_id, exc, exc_info=exc)
    return DebitResult(checked=len(due), errors=errors)


def _debit_one(
    store: SweepStore,
    rail: PaymentRail,
    clock: Clock,
    tenant_id: TenantId,
    payment_id: PaymentId,
    demo_tenant: TenantId | None,
) -> None:
    due = _still_due(store, clock, tenant_id, payment_id, demo_tenant)
    if due is None:
        return
    if due.payment.debit_unknown:
        charge = rail.get_charge(tenant_id, payment_id)
        if charge is None:
            raise LookupError(f"the rail lost track of Payment {payment_id}")
    elif due.stop is None:
        sent: list[bool] = []

        def before_send() -> None:
            _save_sent(store, clock, tenant_id, payment_id, demo_tenant)
            sent.append(True)

        try:
            charge = rail.debit(
                tenant_id,
                due.rail_token,
                due.payment.amount,
                payment_id,
                IdempotencyKey(f"debit_{payment_id}"),
                before_send,
            )
        except _NoLongerDue:
            log.info("Payment %s not debited: it changed during the lookups", payment_id)
            return
        except DebitNotMade:
            if sent:
                with store.transaction(tenant_id) as tx:
                    _take_back_sent(tx, payment_id)
            raise
        if sent and charge is not None and charge.rail_payment_id is None:  # none was made
            with store.transaction(tenant_id) as tx:
                _take_back_sent(tx, payment_id)
                apply_charge(tx, payment_id, charge, decision_time(clock.now()))
            return
        if charge is None:
            # The rail answered for this Payment before, so this is a lookup fault.
            raise LookupError(f"the rail has no charge to debit for Payment {payment_id}")
    else:
        charge = rail.get_charge(tenant_id, payment_id)
        if charge is None and due.payment.rail != "mock":
            raise LookupError(f"the rail lost track of Payment {payment_id}")
        if charge is not None and charge.debit_unknown:
            # Attempted before the Guard kept its own record: a debit may have been made.
            log.error("Payment %s may have been debited before %s", payment_id, due.stop)
        elif charge is None or charge.rail_payment_id is None:  # no debit made: stop it
            log.info("Payment %s not debited: %s", payment_id, due.stop)
            charge = RailCharge(
                payment_id=payment_id,
                status="failed",
                amount=due.payment.amount,
                failure_code=due.stop,
            )
        else:  # a debit whose answer was lost: the money moved, so it settles as reported
            log.warning("Payment %s was debited before %s; not stopping it", payment_id, due.stop)
    with store.transaction(tenant_id) as tx:
        apply_charge(tx, payment_id, charge, decision_time(clock.now()))


class _NoLongerDue(Exception):
    """The debit must not be sent: the Payment, its Mandate or its Agent changed."""


def _save_sent(
    store: SweepStore,
    clock: Clock,
    tenant_id: TenantId,
    payment_id: PaymentId,
    demo_tenant: TenantId | None,
) -> None:
    """Save that the debit is about to be sent, or raise if it must not be."""
    now = decision_time(clock.now())
    with store.transaction(tenant_id) as tx:
        due = _check(tx, now, payment_id, demo_tenant)
        if due is None or due.stop is not None:
            raise _NoLongerDue
        payment = tx.lock_payment(payment_id)
        if payment is None or payment.status != "scheduled" or payment.debit_sent_at is not None:
            raise _NoLongerDue
        tx.update_payment(payment.model_copy(update={"debit_sent_at": now}))


def _take_back_sent(tx: TenantTransaction, payment_id: PaymentId) -> None:
    found = tx.get_payment(payment_id)
    if found is None:
        raise RuntimeError(f"Payment {payment_id} vanished")
    tx.lock_mandate(found.mandate_id)  # before the Payment, as every report takes them
    payment = tx.lock_payment(payment_id)
    if payment is not None and payment.debit_unknown:
        tx.update_payment(payment.model_copy(update={"debit_sent_at": None}))


def _still_due(
    store: SweepStore,
    clock: Clock,
    tenant_id: TenantId,
    payment_id: PaymentId,
    demo_tenant: TenantId | None,
) -> _Due | None:
    """The Payment to debit and whether the Mandate and Agent still allow it, or None if
    it was settled or debited since it was listed."""
    with store.transaction(tenant_id) as tx:
        return _check(tx, decision_time(clock.now()), payment_id, demo_tenant)


def _check(
    tx: TenantTransaction, now: datetime, payment_id: PaymentId, demo_tenant: TenantId | None
) -> _Due | None:
    payment = tx.get_payment(payment_id)
    if payment is None or payment.debit_after is None:
        return None
    # The notice period's end: the real one, or a Demo control's if that came first
    # (expire-now, or settle-now, which ends the notice too).
    notice_ends = ends(
        ends(payment.debit_after, control_for(tx, demo_tenant, "expire_notice", payment_id)),
        control_for(tx, demo_tenant, "settle_now", payment_id),
    )
    undebited = payment.status == "scheduled" and payment.rail_payment_id is None
    if not undebited or notice_ends > now:
        return None
    mandate = tx.lock_mandate(payment.mandate_id)
    decision = tx.get_decision(payment.decision_id)
    if mandate is None or decision is None or mandate.rail_token is None:
        raise RuntimeError(f"Payment {payment_id} lost its Mandate, Decision or Rail token")
    agent = tx.get_agent(decision.agent_id)
    stop = debit_refusal(
        mandate_status=mandate.status(now),
        agent_disabled=agent is None or agent.status == "disabled",
    )
    return _Due(payment, mandate.rail_token, stop)
