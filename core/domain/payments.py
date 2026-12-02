"""Payments: money moving for an allowed Decision or an approved step-up (see GLOSSARY.md).

A Payment is always for exactly its Decision's amount, there is at most one per Decision
(ADR-0014), and its status only moves forward: scheduled, then captured or failed."""

from datetime import datetime
from typing import Annotated, Literal, NewType, Self, cast

from pydantic import AwareDatetime, BaseModel, ConfigDict, StringConstraints

from core.domain.decisions import DecisionId
from core.domain.mandates import MandateId, MandateStatus
from core.domain.money import Money
from core.domain.parties import TenantId
from core.domain.rails import RAIL_MIN_APPROVAL, InstrumentKind, RailName, RailToken

PaymentId = NewType("PaymentId", str)
PaymentStatus = Literal["scheduled", "captured", "failed"]

# Why a Payment can't be made. The Mandate and Agent codes are the Reason codes a Decision
# would give for the same cause.
PaymentRefusal = Literal[
    "DECISION_NOT_PAYABLE",
    "DECISION_ALREADY_PAID",
    "PAYMENT_WINDOW_CLOSED",
    "MANDATE_REVOKED",
    "MANDATE_EXPIRED",
    "MANDATE_NOT_YET_VALID",
    "AGENT_DISABLED",
    "MANDATE_NOT_PAYABLE",
]

_MANDATE_REFUSALS: dict[MandateStatus, PaymentRefusal] = {
    "revoked": "MANDATE_REVOKED",
    "expired": "MANDATE_EXPIRED",
    "not_yet_valid": "MANDATE_NOT_YET_VALID",
}


class PaymentCreate(BaseModel):
    """The body of POST /v1/payments, and the MCP server's `create_payment` input: only
    the Decision. The amount and the instrument come from it and its Mandate."""

    model_config = ConfigDict(extra="forbid")

    decision_id: DecisionId


class Payment(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    payment_id: PaymentId
    tenant_id: TenantId
    decision_id: DecisionId
    mandate_id: MandateId
    amount: Money
    rail: RailName
    status: PaymentStatus
    # The rail's own id for the charge, once the rail has accepted it.
    rail_payment_id: str | None = None
    # The rail's code, only on a failed Payment.
    failure_code: str | None = None
    # When the Pre-debit notice period ends and the card may be debited (ADR-0017). None
    # until the rail says, and on a rail that debits at once.
    debit_after: AwareDatetime | None = None
    instrument_kind: InstrumentKind = "card"
    # One-time UPI only (ADR-0034): the end of the Payment window, by which the Payer must
    # have approved at the rail, and the UPI address the Payer gave, masked.
    approve_by: AwareDatetime | None = None
    upi_address: str | None = None
    # When the Guard was about to send the card debit, saved before sending it (#331). Kept
    # unless the rail certainly made no debit, so it is the Guard's own record that one may
    # have been made, whatever the rail shows.
    debit_sent_at: AwareDatetime | None = None
    # A Late capture (#344): when the rail reported a capture for this Payment after it
    # had failed, and the rail's id for that payment, which needs refunding at the rail.
    # The Payment stays failed: a settled Payment never reopens.
    late_captured_at: AwareDatetime | None = None
    late_capture_rail_payment_id: str | None = None
    created_at: AwareDatetime
    updated_at: AwareDatetime

    @property
    def debit_unknown(self) -> bool:
        """A debit may have been made, and the rail hasn't said: never send another, and
        never fail the Payment, until it does."""
        return (
            self.status == "scheduled"
            and self.debit_sent_at is not None
            and self.rail_payment_id is None
        )

    @property
    def may_be_debited(self) -> bool:
        """The Guard sent the debit, or the rail named its payment: only the rail's own
        payment can then say it failed."""
        return self.debit_sent_at is not None or self.rail_payment_id is not None

    @property
    def awaits_payer(self) -> bool:
        """A one-time UPI Payment the Payer hasn't yet given a UPI address for."""
        return (
            self.instrument_kind == "upi_once"
            and self.status == "scheduled"
            and self.upi_address is None
        )

    @property
    def approval_minutes(self) -> int:
        """The whole minutes the Payer had left to approve when the rail was asked: at
        least one, the shortest a rail waits."""
        if self.approve_by is None:
            raise ValueError("only a one-time UPI Payment waits for the Payer's approval")
        return max(1, int((self.approve_by - self.updated_at).total_seconds() // 60))

    @property
    def rail_asked_at(self) -> datetime:
        """When the rail was asked to charge. On one-time UPI that is the Payer's collect,
        which can be long after the Payment was made; nothing else updates it unanswered."""
        return self.updated_at if self.instrument_kind == "upi_once" else self.created_at

    @property
    def rail_answered(self) -> bool:
        """Whether the rail has ever answered for this Payment's charge."""
        return self.rail_payment_id is not None or self.debit_after is not None

    def debit_due(self, now: datetime) -> bool:
        """Whether the card is to be debited now: the notice period is over and no debit
        has been made yet."""
        return (
            self.status == "scheduled"
            and self.rail_payment_id is None
            and self.debit_after is not None
            and self.debit_after <= now
        )

    def captured_late(self, rail_payment_id: str | None, at: datetime) -> Self | None:
        """This failed Payment with the rail's late capture kept, or None when there is
        nothing new to keep: it isn't failed, or the first late capture is already kept."""
        if self.status != "failed" or self.late_captured_at is not None:
            return None
        return self.model_copy(
            update={"late_captured_at": at, "late_capture_rail_payment_id": rail_payment_id}
        )

    def charged(
        self,
        status: PaymentStatus,
        rail_payment_id: str | None,
        failure_code: str | None,
        at: datetime,
        debit_after: datetime | None = None,
    ) -> Self | None:
        """This Payment after the rail reported on its charge, or None when that changes
        nothing. A settled Payment never reopens, so a late or repeated report is a no-op.
        While scheduled, only news is applied: a first rail payment id or debit time."""
        if self.status != "scheduled":
            return None
        news = (rail_payment_id is not None and self.rail_payment_id is None) or (
            debit_after is not None and self.debit_after is None
        )
        if status == "scheduled" and not news:
            return None
        return self.model_copy(
            update={
                "status": status,
                "rail_payment_id": self.rail_payment_id or rail_payment_id,
                "failure_code": failure_code if status == "failed" else None,
                "debit_after": self.debit_after or debit_after,
                "updated_at": at,
            }
        )


def payment_refusal(
    *,
    payable_until: datetime | None,
    already_paid: bool,
    mandate_status: MandateStatus,
    agent_disabled: bool,
    rail_token: RailToken | None,
    rails: frozenset[RailName],
    now: datetime,
) -> PaymentRefusal | None:
    """Why the Decision can't be paid at `now`, or None if it can. `payable_until` is None
    unless the Decision was allowed or its step-up approved. `rails` are the rails this
    deployment reaches; the Payment goes to its Rail token's rail (ADR-0033)."""
    if payable_until is None:
        return "DECISION_NOT_PAYABLE"
    if already_paid:
        return "DECISION_ALREADY_PAID"
    if now >= payable_until:
        return "PAYMENT_WINDOW_CLOSED"
    if stop := debit_refusal(mandate_status=mandate_status, agent_disabled=agent_disabled):
        return stop
    if rail_token is None or rail_token.rail not in rails:
        return "MANDATE_NOT_PAYABLE"
    return None


def debit_refusal(*, mandate_status: MandateStatus, agent_disabled: bool) -> PaymentRefusal | None:
    """Why the card can't be debited for a Payment now, or None if it can: the Mandate
    must still be active and the Agent enabled, at payment time and again at the debit."""
    if mandate_status != "active":
        return _MANDATE_REFUSALS[mandate_status]
    if agent_disabled:
        return "AGENT_DISABLED"
    return None


# Why the Payer's UPI address can't be sent to the rail for a Payment (ADR-0034).
CollectRefusal = Literal[
    "NOT_UPI_PAYMENT",
    "PAYMENT_NOT_AWAITING_PAYER",
    "PAYMENT_WINDOW_CLOSED",
    "MANDATE_REVOKED",
    "MANDATE_EXPIRED",
    "MANDATE_NOT_YET_VALID",
    "AGENT_DISABLED",
]

# A UPI address (VPA): a handle, `@`, and the payment provider's name.
_UPI_ADDRESS = r"^[A-Za-z0-9._\-]{2,64}@[A-Za-z][A-Za-z0-9]{1,63}$"


class UpiCollect(BaseModel):
    """The body of POST /v1/payments/{id}/upi-collect: the address the Payer typed. It
    goes to the rail for this request only; only its masked form is kept."""

    model_config = ConfigDict(extra="forbid")

    upi_address: Annotated[str, StringConstraints(pattern=_UPI_ADDRESS)]


def mask_upi_address(address: str) -> str:
    """`asha.k@okbank` -> `as•••@okbank`: enough for the Payer to recognise it."""
    handle, provider = address.split("@", 1)
    return f"{handle[:2]}•••@{provider}"


def collect_refusal(
    payment: Payment, *, mandate_status: MandateStatus, agent_disabled: bool, now: datetime
) -> CollectRefusal | None:
    """Why the Payer's UPI address can't go to the rail for `payment` now, or None if it
    can: a one-time UPI Payment still waiting for the Payer, within its Payment window,
    whose Mandate and Agent still allow it."""
    if payment.instrument_kind != "upi_once":
        return "NOT_UPI_PAYMENT"
    if not payment.awaits_payer:
        return "PAYMENT_NOT_AWAITING_PAYER"
    if payment.approve_by is None or now >= payment.approve_by:
        return "PAYMENT_WINDOW_CLOSED"
    if payment.approve_by - now < RAIL_MIN_APPROVAL[payment.rail]:
        return "PAYMENT_WINDOW_CLOSED"  # the rail's shortest collect would outlive it
    stop = debit_refusal(mandate_status=mandate_status, agent_disabled=agent_disabled)
    return None if stop is None else cast(CollectRefusal, stop)


SettledStatus = Literal["captured", "failed"]


class RailReport(BaseModel):
    """What a rail event says about one of our Payments, read from the rail's own format by
    its adapter. Only the fields we act on or keep."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    event_type: str
    payment_id: PaymentId
    rail_payment_id: str
    status: SettledStatus
    amount: Money
    failure_code: str | None = None

    def to_event(self, event_id: str, tenant_id: TenantId, at: datetime) -> "RailEvent":
        return RailEvent(
            event_id=event_id,
            tenant_id=tenant_id,
            event_type=self.event_type,
            payment_id=self.payment_id,
            rail_payment_id=self.rail_payment_id,
            status=self.status,
            failure_code=self.failure_code,
            received_at=at,
        )


class RailEvent(BaseModel):
    """A rail event we acted on, kept so a redelivery is recognised. Never the payload:
    no card, contact or personal details (non-negotiable 7)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    event_id: str
    tenant_id: TenantId
    event_type: str
    payment_id: PaymentId
    rail_payment_id: str
    status: SettledStatus
    failure_code: str | None
    received_at: AwareDatetime
