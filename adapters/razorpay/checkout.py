"""RazorpayCheckout: registers a card through Razorpay's test Checkout (#301, ADR-0035).

A registration is a Razorpay customer and a ₹1 order carrying a `token` object. The Payer
pays it in Checkout, on Razorpay's own page, and Razorpay keeps a card token for later
debits. No card detail reaches us. The order holds our Tenant id and a registration mark in
its notes and never a Payment id, so its Rail webhooks match no Payment.

Nothing is stored here: a registration is read back from its order.
"""

import hashlib
import logging
import re
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from pydantic import SecretStr

from adapters.razorpay.api import RazorpayApi, RazorpayRefused
from adapters.razorpay.webhooks import TENANT_NOTE
from core.domain.money import Money
from core.domain.parties import TenantId
from core.domain.payments import PaymentId
from core.domain.rails import RailToken
from core.ports import CardRegistration, IdempotencyKey, RailOrder, RailUnavailable
from core.settings import Settings

log = logging.getLogger(__name__)

# The notes key that marks a card registration's order.
REGISTRATION_NOTE = "agentpay_card_registration"
# Razorpay's smallest charge: what it takes to register a card.
REGISTRATION_AMOUNT = Money(minor=100, currency="INR")
# The most one debit on the token may be, and how long the Payer allows debits for.
_TOKEN_MAX_MINOR = 1_000_000
_TOKEN_LIFE = timedelta(days=30)
_ORDER_ID = re.compile(r"order_\w+")
_CUSTOMER = {
    "name": "Asha demo",
    "email": "asha.demo@example.com",
    "contact": "9000090000",
    "fail_existing": "0",  # every demo visitor plays the one Asha
}


class RazorpayCheckout:
    def __init__(
        self,
        key_id: str,
        key_secret: SecretStr,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._key_id = key_id
        self._api = RazorpayApi(key_id, key_secret, transport)

    @classmethod
    def from_settings(cls, settings: Settings) -> "RazorpayCheckout":
        if settings.razorpay_key_id is None or settings.razorpay_key_secret is None:
            raise ValueError("AGENTPAY_RAZORPAY_KEY_ID and AGENTPAY_RAZORPAY_KEY_SECRET are needed")
        return cls(settings.razorpay_key_id, settings.razorpay_key_secret)

    def start(self, tenant_id: TenantId, idempotency_key: IdempotencyKey) -> CardRegistration:
        # Razorpay orders take no idempotency key, so the order is looked up by a receipt
        # made from ours. Its search lags (ADR-0014): a retry inside the lag can make a
        # second order, which nobody pays.
        key = hashlib.sha256(f"{tenant_id}:{idempotency_key}".encode()).hexdigest()
        receipt = f"reg_{key[:32]}"
        try:
            listed = self._api.get("/orders", {"receipt": receipt})["items"]
            order = next((o for o in listed if _ours(o, tenant_id)), None)
            if order is None:
                customer = self._api.post("/customers", _CUSTOMER)
                order = self._api.post("/orders", self._order(tenant_id, receipt, customer["id"]))
            return self._registration(order)
        except RazorpayRefused as refused:
            log.warning("Razorpay refused a card registration: %s", refused)
            raise RailUnavailable(f"Razorpay refused a card registration: {refused}") from None
        except (KeyError, TypeError, ValueError):
            raise RailUnavailable("Razorpay's answer wasn't a card registration") from None

    def find(self, tenant_id: TenantId, registration_id: str) -> CardRegistration | None:
        if _ORDER_ID.fullmatch(registration_id) is None:  # it goes into a URL
            return None
        try:
            order = self._api.get(f"/orders/{registration_id}")
        except RazorpayRefused:
            return None
        if not _ours(order, tenant_id):
            return None
        try:
            paid = self._api.get(f"/orders/{registration_id}/payments")["items"]
            registration = self._registration(order)
            # A failed try in Checkout leaves the order payable, so the Payer can try again.
            done = next((p for p in paid if p["status"] == "captured" and p.get("token_id")), None)
            if done is None:
                return registration
            token = RailToken(
                rail="razorpay",
                customer_ref=registration.customer_ref,
                token_ref=done["token_id"],
                display="Test card",
            )
            return registration.model_copy(update={"charge_id": done["id"], "rail_token": token})
        except RazorpayRefused as refused:
            raise RailUnavailable(f"Razorpay refused a lookup: {refused}") from None
        except (KeyError, TypeError, ValueError):
            raise RailUnavailable("Razorpay's answer wasn't a card registration") from None

    def order_for(self, tenant_id: TenantId, payment_id: PaymentId) -> RailOrder | None:
        try:
            listed = self._api.get("/orders", {"receipt": payment_id})["items"]
            found = next(
                (o for o in listed if (o.get("notes") or {}).get(TENANT_NOTE) == tenant_id), None
            )
            if found is None:
                return None
            order = self._api.get(f"/orders/{found['id']}")  # the search leaves the notice out
            notice = order.get("notification") or {}
            after = notice.get("payment_after")
            return RailOrder(
                order_id=order["id"],
                status=order["status"],
                amount=Money(minor=order["amount"], currency=order["currency"]),
                notice_status=notice.get("status"),
                debit_after=None if after is None else datetime.fromtimestamp(after, UTC),
            )
        except RazorpayRefused as refused:
            raise RailUnavailable(f"Razorpay refused a lookup: {refused}") from None
        except (KeyError, TypeError, ValueError):
            raise RailUnavailable("Razorpay's answer wasn't an order") from None

    def upi_token(self) -> RailToken:
        try:
            # The customer already there, if there is one: asking again makes no other.
            customer = self._api.post("/customers", _CUSTOMER)
            return RailToken(
                rail="razorpay",
                customer_ref=customer["id"],
                token_ref="upi_once",  # noqa: S106 - not a password
                display="UPI",
                instrument_kind="upi_once",
            )
        except RazorpayRefused as refused:
            raise RailUnavailable(f"Razorpay refused a customer: {refused}") from None
        except (KeyError, TypeError, ValueError):
            raise RailUnavailable("Razorpay's answer wasn't a customer") from None

    def _order(self, tenant_id: TenantId, receipt: str, customer_ref: str) -> dict[str, Any]:
        expires = datetime.now(UTC) + _TOKEN_LIFE
        return {
            "amount": REGISTRATION_AMOUNT.minor,
            "currency": REGISTRATION_AMOUNT.currency,
            "customer_id": customer_ref,
            "method": "card",
            "payment_capture": True,
            "token": {
                "max_amount": _TOKEN_MAX_MINOR,
                "expire_at": int(expires.timestamp()),
                "frequency": "as_presented",
            },
            "receipt": receipt,
            "notes": {TENANT_NOTE: tenant_id, REGISTRATION_NOTE: customer_ref},
        }

    def _registration(self, order: dict[str, Any]) -> CardRegistration:
        return CardRegistration(
            registration_id=order["id"],
            key_id=self._key_id,
            customer_ref=order["notes"][REGISTRATION_NOTE],
            amount=Money(minor=order["amount"], currency=order["currency"]),
        )


def _ours(order: dict[str, Any], tenant_id: TenantId) -> bool:
    notes = order.get("notes")  # [] when empty
    if not isinstance(notes, dict):
        return False
    return notes.get(TENANT_NOTE) == tenant_id and REGISTRATION_NOTE in notes
