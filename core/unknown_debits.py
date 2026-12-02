"""An operator fails a card debit whose outcome is unknown, by hand (#345, ADR-0037).

A debit the Guard sent and never heard back about is never failed on a guess (#331,
ADR-0017): only the rail's own payment can end it. If the rail never lists one, the
Payment would stay scheduled, and its amount in Spent this month, for good. This lets an
operator end that, and refuses unless all of these hold:

- the Payment's debit outcome is unknown: scheduled, its debit sent, no rail payment id;
- the debit was sent at least `MIN_AGE` ago;
- the operator's own lookup on the rail, made here, answers and shows no payment.

It then fails the Payment through the same transition every rail report uses, so its
Decision is Voided, its `payment` Audit record carries the operator's reason and the
`payment.failed` Tenant event is published. It never records a capture. A capture the rail
reports later leaves the Payment failed and is a Late capture (#344)."""

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Literal

from core.charges import apply_charge
from core.domain.payments import PaymentId
from core.domain.rails import RailName
from core.ports import Clock, PaymentRail, RailCharge, TenantId, UnitOfWork

log = logging.getLogger(__name__)

MIN_AGE = timedelta(hours=72)
OPERATOR_FAILED_UNKNOWN_DEBIT = "OPERATOR_FAILED_UNKNOWN_DEBIT"
MAX_REASON = 500

UnknownDebitRefusal = Literal[
    "not_found",
    "already_settled",
    "not_unknown",
    "too_young",
    "rail_shows_payment",
    "rail_lookup_failed",
]


@dataclass(frozen=True)
class UnknownDebitOutcome:
    """None as the refusal means the Payment was failed. The message never repeats the
    operator's reason."""

    refusal: UnknownDebitRefusal | None
    message: str


def fail_unknown_debit(
    store: UnitOfWork,
    rails: Mapping[RailName, PaymentRail],
    tenant_id: TenantId,
    payment_id: PaymentId,
    reason: str,
    clock: Clock,
) -> UnknownDebitOutcome:
    """Fail the Tenant's Payment whose card debit outcome is unknown, or say why not.
    Changes nothing unless it fails it. Raises ValueError on a blank or overlong reason."""
    reason = reason.strip()
    if not reason:
        raise ValueError("a reason is required")
    if len(reason) > MAX_REASON:
        raise ValueError(f"the reason must be at most {MAX_REASON} characters")
    now = clock.now()
    with store.transaction(tenant_id) as tx:
        payment = tx.get_payment(payment_id)
    if payment is None:
        return _refused("not_found", f"No Payment {payment_id} for Tenant {tenant_id}.")
    if payment.status != "scheduled":
        return _refused(
            "already_settled",
            f"Payment {payment_id} is already settled ({payment.status}); nothing to do.",
        )
    if not payment.debit_unknown or payment.debit_sent_at is None:
        return _refused(
            "not_unknown",
            f"Payment {payment_id}'s debit outcome isn't unknown: its debit wasn't sent, "
            "or the rail has named its payment. The worker settles it.",
        )
    if now - payment.debit_sent_at < MIN_AGE:
        hours = MIN_AGE.total_seconds() / 3600
        return _refused(
            "too_young",
            f"Payment {payment_id}'s debit was sent at {payment.debit_sent_at.isoformat()}, "
            f"under {hours:g} hours ago. Wait until "
            f"{(payment.debit_sent_at + MIN_AGE).isoformat()}.",
        )
    rail = rails.get(payment.rail)
    if rail is None:
        return _refused(
            "rail_lookup_failed",
            f"This deployment doesn't reach the {payment.rail} rail, so it can't check it.",
        )
    try:
        charge = rail.get_charge(tenant_id, payment_id)
    except Exception as exc:
        log.warning("rail lookup for Payment %s failed: %s", payment_id, type(exc).__name__)
        return _refused(
            "rail_lookup_failed",
            f"The {payment.rail} rail didn't answer for Payment {payment_id} "
            f"({type(exc).__name__}). Nothing changed; try again later.",
        )
    if charge is None:
        return _refused(
            "rail_lookup_failed",
            f"The {payment.rail} rail lists no charge for Payment {payment_id}, though it "
            "answered for it before: a lookup fault. Nothing changed; try again later.",
        )
    if charge.rail_payment_id is not None or charge.status == "captured":
        return _refused(
            "rail_shows_payment",
            f"The {payment.rail} rail shows a payment for Payment {payment_id} "
            f"({charge.rail_payment_id}, {charge.status}). The worker settles it from that.",
        )
    failure = RailCharge(
        payment_id=payment_id,
        status="failed",
        amount=payment.amount,
        failure_code=OPERATOR_FAILED_UNKNOWN_DEBIT,
    )
    with store.transaction(tenant_id) as tx:
        current = apply_charge(tx, payment_id, failure, now, operator_reason=reason)
    if current.failure_code != OPERATOR_FAILED_UNKNOWN_DEBIT or current.updated_at != now:
        return _refused(
            "already_settled",
            f"Payment {payment_id} changed while the rail was checked ({current.status}); "
            "nothing was done.",
        )
    log.warning("an operator failed Payment %s, whose debit outcome was unknown", payment_id)
    return UnknownDebitOutcome(
        None,
        f"Failed Payment {payment_id} with {OPERATOR_FAILED_UNKNOWN_DEBIT}; its Decision is "
        "Voided and the reason is in its Audit record.",
    )


def _refused(refusal: UnknownDebitRefusal, message: str) -> UnknownDebitOutcome:
    return UnknownDebitOutcome(refusal, message)
