"""What the SDK takes and returns: plain dataclasses, no dependencies."""

from dataclasses import dataclass
from typing import Any, Literal


@dataclass(frozen=True)
class Money:
    """An amount in integer minor units (paise, cents) and an ISO currency. Never a float."""

    minor: int
    currency: str

    def to_json(self) -> dict[str, Any]:
        return {"minor": self.minor, "currency": self.currency}


@dataclass(frozen=True)
class Merchant:
    id: str
    name: str
    mcc: str  # four digits, as a string

    def to_json(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "mcc": self.mcc}


@dataclass(frozen=True)
class LineItem:
    description: str
    quantity: int
    unit_amount: Money

    def to_json(self) -> dict[str, Any]:
        return {
            "description": self.description,
            "quantity": self.quantity,
            "unit_amount": self.unit_amount.to_json(),
        }


PayStatus = Literal[
    "paid",  # a Payment was created: the money is moving
    "pending",  # still waiting for the Payer to approve; call `resume` later
    "declined",  # the Payer said no
    "expired",  # the approval window passed without an answer
    "blocked",  # the policy said no, or an approval was blocked: see reason_codes
]


@dataclass(frozen=True)
class PayResult:
    """The whole outcome of `Guard.pay`, in one place."""

    status: PayStatus
    outcome: str  # the Decision's outcome: allow, step_up or block
    reason_codes: tuple[str, ...]
    decision_id: str
    payment_id: str | None = None
    payment_status: str | None = None
    intent_id: str | None = None

    @property
    def paid(self) -> bool:
        return self.status == "paid"
