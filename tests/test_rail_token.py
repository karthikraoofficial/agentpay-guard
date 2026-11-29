"""A Rail token's Instrument kind (#302): a card, or one-time UPI, on which the Payer gives
a UPI address for each Payment. The address is never on the token."""

import pytest
from pydantic import ValidationError

from core.domain.rails import RailToken

CARD = {
    "rail": "mock",
    "customer_ref": "cust_mock",
    "token_ref": "token_mock_captures",
    "display": "visa •••• 1111",
}
UPI = CARD | {"token_ref": "token_mock_upi", "display": "UPI", "instrument_kind": "upi_once"}


def test_a_rail_token_is_a_card_unless_it_says_otherwise() -> None:
    assert RailToken.model_validate(CARD).instrument_kind == "card"


def test_a_card_token_serialises_as_it_did_before_instrument_kinds() -> None:
    """Mandate snapshots in old Audit records must replay byte-identical."""
    assert RailToken.model_validate(CARD).model_dump() == CARD


def test_a_one_time_upi_token_on_the_mock_rail_says_so() -> None:
    token = RailToken.model_validate(UPI)

    assert token.instrument_kind == "upi_once"
    assert token.model_dump() == UPI


def test_razorpay_takes_no_one_time_upi_token_yet() -> None:
    with pytest.raises(ValidationError, match="upi_once"):
        RailToken.model_validate(UPI | {"rail": "razorpay"})


def test_a_rail_token_never_shows_a_upi_address() -> None:
    """The refs can't hold one either: their pattern has no `@`."""
    with pytest.raises(ValidationError, match="UPI address"):
        RailToken.model_validate(UPI | {"display": "UPI asha@okbank"})
