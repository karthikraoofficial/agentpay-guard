"""The window-end step (ADR-0034): a one-time UPI Payment whose Payer gave no UPI address
by the end of its Payment window is failed, and its Decision Voided, so an allow never
turns into a late charge. The worker runs it each interval, before the rails' passes.

Nothing reached the rail for such a Payment, so the rail isn't asked. The Payment is
checked again under the Mandate's lock, so a Payer's address sent at the last moment
either reached the rail first (and the Payment is left to it) or is refused after."""

import logging
from dataclasses import dataclass

from core.charges import apply_charge
from core.domain.decisions import decision_time
from core.ports import Clock, RailCharge
from core.reconcile import SweepStore

log = logging.getLogger(__name__)

# The failure code of a one-time UPI Payment the Payer never approved.
UPI_NOT_APPROVED = "UPI_NOT_APPROVED"


@dataclass(frozen=True)
class WindowResult:
    checked: int
    errors: int


def run_upi_window_step(store: SweepStore, clock: Clock) -> WindowResult:
    now = decision_time(clock.now())
    due = store.unapproved_payments(now)
    errors = 0
    for tenant_id, payment_id in due:
        try:
            with store.transaction(tenant_id) as tx:
                found = tx.get_payment(payment_id)
                if found is None:
                    continue
                tx.lock_mandate(found.mandate_id)
                payment = tx.lock_payment(payment_id)
                if payment is None or not payment.awaits_payer:
                    continue  # the Payer's address got there first
                log.info("UPI Payment %s not approved in its window; failing it", payment_id)
                failed = RailCharge(
                    payment_id=payment_id,
                    status="failed",
                    amount=payment.amount,
                    failure_code=UPI_NOT_APPROVED,
                )
                apply_charge(tx, payment_id, failed, now)
        except Exception as exc:  # one Payment's trouble never stops the step
            errors += 1
            log.error("window end of Payment %s failed: %r", payment_id, exc, exc_info=exc)
    return WindowResult(checked=len(due), errors=errors)
