"""The hosted demo's real modes. Real card mode (#301, ADR-0035): register a card through
Razorpay's test Checkout, and read a real Payment's Razorpay order. Real UPI mode (#304):
the Rail token its Mandate takes.

- `POST /v1/demo/card-registrations`: begin a registration. The answer is what Checkout
  needs to open: the public key id, the customer and the ₹1 order (`registration_id`).
- `GET /v1/demo/card-registrations/{id}`: `pending` until the Payer has paid in Checkout,
  then `registered`, with the Rail token to grant a Mandate with and the id of the ₹1
  charge. That charge is Razorpay's and is not a Payment: nothing of it is recorded.
- `GET /v1/demo/payments/{id}/rail-order`: the Payment's Razorpay order, read from
  Razorpay. `not_listed` until Razorpay's search finds it, about 25 s after it was made.
- `POST /v1/demo/upi-tokens`: a one-time UPI Rail token naming the demo's Razorpay customer,
  whose email and contact a collect needs. It holds no UPI address (ADR-0034).

Mounted with the Demo controls, for the Demo Tenant only, with the `manage` scope. Without
Razorpay each answers 404. No answer holds a secret: Checkout's key id is public.
"""

import logging
from typing import Literal

from fastapi import APIRouter, Request, Response
from pydantic import AwareDatetime, BaseModel

from api.deps import CardCheckoutDep, ClockDep, IdemKey, ManageTenant, SettingsDep, StoreDep
from api.errors import ApiError
from api.idempotency import request_hash, run_idempotent
from core.domain.money import Money
from core.domain.payments import PaymentId
from core.domain.rails import RailToken
from core.ports import CardCheckout, CardRegistration, RailUnavailable, TenantId
from core.settings import Settings

log = logging.getLogger(__name__)
router = APIRouter(prefix="/v1/demo", tags=["demo controls"])


class CardRegistrationOut(BaseModel):
    registration_id: str
    key_id: str
    customer_ref: str
    amount: Money
    status: Literal["pending", "registered"]
    charge_id: str | None
    rail_token: RailToken | None


class UpiTokenOut(BaseModel):
    rail_token: RailToken


class RailOrderOut(BaseModel):
    payment_id: str
    rail_order_id: str | None
    # Razorpay's own word for the order, or `not_listed` before its search finds it.
    status: str
    amount: Money | None = None
    notice_status: str | None = None
    debit_after: AwareDatetime | None = None


def _out(found: CardRegistration) -> CardRegistrationOut:
    return CardRegistrationOut(
        registration_id=found.registration_id,
        key_id=found.key_id,
        customer_ref=found.customer_ref,
        amount=found.amount,
        status="pending" if found.rail_token is None else "registered",
        charge_id=found.charge_id,
        rail_token=found.rail_token,
    )


def _checkout(
    tenant: TenantId, settings: Settings, checkout: CardCheckout | None, what: str
) -> CardCheckout:
    if checkout is None or tenant != settings.demo_controls_tenant_id:
        raise ApiError(404, "NOT_FOUND", f"No {what}.")
    return checkout


def _unavailable(error: RailUnavailable) -> ApiError:
    log.warning("real card mode: %s", error)
    return ApiError(
        503, "RAIL_UNAVAILABLE", "Razorpay didn't answer. Try again.", headers={"Retry-After": "5"}
    )


@router.post("/card-registrations", status_code=201, response_model=CardRegistrationOut)
def start_registration(
    request: Request,
    tenant: ManageTenant,
    store: StoreDep,
    clock: ClockDep,
    settings: SettingsDep,
    card_checkout: CardCheckoutDep,
    key: IdemKey,
) -> Response:
    checkout = _checkout(tenant, settings, card_checkout, "card registrations")
    with store.transaction(tenant) as tx:
        stored = tx.get_idempotency_record(key)
    made: list[CardRegistration] = []
    if stored is None or stored.expired(clock.now()):
        # The rail call is outside any transaction. Two requests with one key find the same
        # order, or make one nobody pays; the first answer kept is the one both get.
        try:
            made.append(checkout.start(tenant, key))
        except RailUnavailable as error:
            raise _unavailable(error) from None
    with store.transaction(tenant) as tx:
        return run_idempotent(
            tx, key, request_hash(request, None), clock, lambda _: (201, _out(made[0]))
        )


@router.get("/card-registrations/{registration_id}", response_model=CardRegistrationOut)
def get_registration(
    registration_id: str,
    tenant: ManageTenant,
    settings: SettingsDep,
    card_checkout: CardCheckoutDep,
) -> CardRegistrationOut:
    what = f"card registration {registration_id}"
    checkout = _checkout(tenant, settings, card_checkout, what)
    try:
        found = checkout.find(tenant, registration_id)
    except RailUnavailable as error:
        raise _unavailable(error) from None
    if found is None:
        raise ApiError(404, "NOT_FOUND", f"No {what}.")
    return _out(found)


@router.post("/upi-tokens", status_code=201, response_model=UpiTokenOut)
def make_upi_token(
    request: Request,
    tenant: ManageTenant,
    store: StoreDep,
    clock: ClockDep,
    settings: SettingsDep,
    card_checkout: CardCheckoutDep,
    key: IdemKey,
) -> Response:
    checkout = _checkout(tenant, settings, card_checkout, "UPI tokens")
    with store.transaction(tenant) as tx:
        stored = tx.get_idempotency_record(key)
    made: list[RailToken] = []
    if stored is None or stored.expired(clock.now()):
        # Outside any transaction, as a registration is. Asking twice finds one customer.
        try:
            made.append(checkout.upi_token())
        except RailUnavailable as error:
            raise _unavailable(error) from None
    with store.transaction(tenant) as tx:
        return run_idempotent(
            tx,
            key,
            request_hash(request, None),
            clock,
            lambda _: (201, UpiTokenOut(rail_token=made[0])),
        )


@router.get("/payments/{payment_id}/rail-order", response_model=RailOrderOut)
def get_rail_order(
    payment_id: str,
    tenant: ManageTenant,
    store: StoreDep,
    settings: SettingsDep,
    card_checkout: CardCheckoutDep,
) -> RailOrderOut:
    checkout = _checkout(tenant, settings, card_checkout, f"Razorpay order for {payment_id}")
    with store.transaction(tenant) as tx:
        payment = tx.get_payment(PaymentId(payment_id))
    if payment is None or payment.rail != "razorpay":
        raise ApiError(404, "NOT_FOUND", f"No Razorpay order for {payment_id}.")
    try:
        order = checkout.order_for(tenant, payment.payment_id)
    except RailUnavailable as error:
        raise _unavailable(error) from None
    if order is None:
        return RailOrderOut(payment_id=payment_id, rail_order_id=None, status="not_listed")
    return RailOrderOut(
        payment_id=payment_id,
        rail_order_id=order.order_id,
        status=order.status,
        amount=order.amount,
        notice_status=order.notice_status,
        debit_after=order.debit_after,
    )
