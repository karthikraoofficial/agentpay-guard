"""Rails and Rail tokens: which rail a Mandate's instrument is on (see GLOSSARY.md)."""

import re
from datetime import timedelta
from typing import Annotated, Any, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    SerializerFunctionWrapHandler,
    StringConstraints,
    model_serializer,
    model_validator,
)

RailName = Literal["razorpay", "mock"]

# The currencies each rail can charge. Razorpay recurring payments are INR only; the mock
# rail takes whatever the Mandate is in (None).
RAIL_CURRENCIES: dict[RailName, frozenset[str] | None] = {
    "razorpay": frozenset({"INR"}),
    "mock": None,
}

# How the Payer pays (see GLOSSARY.md): a card the Agent's Payments debit unattended, or
# one-time UPI, on which the Payer approves each Payment at the rail (ADR-0034).
InstrumentKind = Literal["card", "upi_once"]

# The Instrument kinds each rail takes.
RAIL_INSTRUMENTS: dict[RailName, frozenset[InstrumentKind]] = {
    "razorpay": frozenset({"card", "upi_once"}),
    "mock": frozenset({"card", "upi_once"}),
}

# The shortest time a rail can give the Payer to approve a one-time UPI Payment. With less
# of the Payment window left, the Payer isn't asked: the approval could outlive it (#303).
RAIL_MIN_APPROVAL: dict[RailName, timedelta] = {
    "razorpay": timedelta(minutes=5),
    "mock": timedelta(0),
}

# The failure code of a charge whose Pre-debit notice the rail marked failed: the rail
# refuses any debit after it, so the Payment fails instead of waiting for one (ADR-0017).
RAIL_NOTICE_FAILED = "RAIL_NOTICE_FAILED"

_Ref = Annotated[str, StringConstraints(min_length=1, max_length=64, pattern=r"^[\w\-]+$")]
_Display = Annotated[str, StringConstraints(min_length=1, max_length=40)]

# 13 to 19 digits, optionally split by spaces or dashes: the shape of a card number (PAN).
_PAN_LIKE = re.compile(r"\d(?:[ -]?\d){12,18}")


class RailToken(BaseModel):
    """The rail's reference to the Payer's instrument: refs and a masked display value only,
    never a card number, UPI address or UPI PIN (non-negotiable 7)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rail: RailName
    customer_ref: _Ref
    token_ref: _Ref
    display: _Display
    instrument_kind: InstrumentKind = "card"

    def charges_in(self, currency: str) -> bool:
        allowed = RAIL_CURRENCIES[self.rail]
        return allowed is None or currency in allowed

    @model_validator(mode="after")
    def _no_card_number(self) -> Self:
        for value in (self.customer_ref, self.token_ref, self.display):
            if _PAN_LIKE.search(value):
                raise ValueError("a Rail token must not contain a card number")
        if "@" in self.display:
            raise ValueError("a Rail token must not show a UPI address")
        if self.instrument_kind not in RAIL_INSTRUMENTS[self.rail]:
            raise ValueError(f"the {self.rail} rail takes no {self.instrument_kind} token")
        return self

    @model_serializer(mode="wrap")
    def _omit_card_kind(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """Leave `instrument_kind` out for a card, so a Mandate snapshot in an Audit record
        keeps the exact bytes it had before Instrument kinds existed."""
        data: dict[str, Any] = handler(self)
        if data.get("instrument_kind") == "card":
            del data["instrument_kind"]
        return data
