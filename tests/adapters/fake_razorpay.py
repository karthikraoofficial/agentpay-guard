"""A fake Razorpay API behind an httpx transport, shaped by what the real test account
returned when probed:

- `GET /orders?receipt=` lists orders without their `notification`; `GET /orders/{id}`
  includes it.
- An order's notification sets `payment_after` to 36 h 5 min after the order (ADR-0017).
- A notification for a token Razorpay doesn't know is a 400 `BAD_REQUEST_ERROR`.
- A notice can be marked `failed` (seen on a token with many open notices, #85); every
  recurring payment on that order then fails `pre_debit_notification_failed`.
- A recurring payment before the notice is delivered fails `pre_debit_notification_failed`;
  after delivery but before `payment_after`, `input_validation_failed` ("Debit can be
  attempted 36 hours after..."). Neither creates a payment.
- Refunds (#210): `POST /payments/{id}/refund` on a captured payment makes a refund,
  `GET /payments/{id}/refunds` lists them. A refund of an uncaptured payment, or beyond
  what is left of it, is a 400 `BAD_REQUEST_ERROR`.
- A refund list holds the newest 10 unless `count` asks for more. A payment's
  `amount_refunded` counts a refund even once the list has lost it (`lose_refunds`), as
  Razorpay's did on 2026-12-01 (#339).
- `GET /payments/{id}` is never behind, unlike the receipt search (#333, probed 2026-11-30).
- One-time UPI (#303, probed 2026-11-29): `POST /payments/create/upi` answers only the
  payment's id, whatever the address. A `failure@` payment then fails `BAD_REQUEST_ERROR`;
  any other is captured. A paid order refuses another collect; an order whose payment
  failed takes one, which can capture. An expiry under 5 minutes is refused.
- Card registration (#301, measured in #299): an order with a `token` object is paid in
  Checkout (`complete_checkout`), which captures it and makes a card token. A customer
  name holding `#` is refused, as Razorpay refuses it.
"""

import json
import threading
from dataclasses import dataclass, field
from typing import Any, ClassVar, Literal

import httpx

NOTICE_SECONDS = 36 * 3600 + 5 * 60
CREATED_AT = 1_793_391_196  # 2026-10-30T20:13:16Z, the prototype's notice order


DebitFault = Literal[
    "500 attempted",
    "500 silent",
    "timeout silent",
    "made but hidden",
    "answer unreadable",
    "rate limited",
    "not connected",
]


@dataclass
class FakeRazorpay:
    EMAIL: ClassVar[str] = "payer@example.com"
    CONTACT: ClassVar[str] = "9000090000"

    tokens: set[str] = field(default_factory=set)
    orders: list[dict[str, Any]] = field(default_factory=list)
    payments: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    token_expiry: dict[str, int] = field(default_factory=dict)
    requests: list[httpx.Request] = field(default_factory=list)
    # Knobs: the next call answers with this status, or times out (optionally after
    # the order was made, so the caller never hears that it exists).
    next_status: int | None = None
    next_times_out: bool = False
    times_out_after_creating: bool = False
    # The fake's clock (epoch seconds), whether notices get delivered, and whether every
    # recurring payment is refused outright.
    now: int = CREATED_AT
    notice_delivered: bool = True
    refuse_debits: bool = False
    # How the next debit goes wrong (#331): a 500 that raises `attempts` and makes nothing
    # (seen on 2026-11-29); a 500 or timeout that shows nothing; a payment made, but the
    # answer lost and Razorpay showing nothing until `reveal()`; or a call refused before
    # Razorpay reads it (429), or never connected.
    debit_goes_wrong: DebitFault | None = None
    _hidden: list[tuple[dict[str, Any], dict[str, Any]]] = field(default_factory=list)
    # Tokens whose notices Razorpay marks failed, just after the order is made.
    failed_notices: set[str] = field(default_factory=set)
    # Razorpay payment id -> its refunds; the status a new refund answers with; and
    # whether the next refund call times out after the refund is made.
    refunds: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    refund_status: str = "processed"
    refund_times_out_after_creating: bool = False
    # One-time UPI: whether collects wait for the Payer, and time out before or after.
    collects_pending: bool = False
    collect_fails_before: bool = False
    collect_times_out_after: bool = False
    # Whether the receipt search finds new orders (Razorpay's lags about 25 s, ADR-0014).
    receipts_listed: bool = True
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    def settle(self, receipt: str, status: str = "captured", error_code: str | None = None) -> str:
        """Razorpay finishes the debit on the order with the receipt (making one if none
        was made); returns the payment's id."""
        order = next(o for o in self.orders if o["receipt"] == receipt)
        items = self.payments.setdefault(order["id"], [])
        pending = [p for p in items if p["status"] == "created"]
        if pending:
            pending[0].update(status=status, error_code=error_code)
            return str(pending[0]["id"])
        payment = self._payment(order, order["notes"])
        payment.update(status=status, error_code=error_code, created_at=self.now + 200_000)
        return str(payment["id"])

    def reveal(self) -> None:
        """Razorpay now lists the debits it made but hid."""
        for order, payment in self._hidden:
            order["attempts"] += 1
            self.payments.setdefault(order["id"], []).append(payment)
        self._hidden.clear()

    def complete_checkout(self, order_id: str, status: str = "captured") -> str:
        """A person pays a registration order in Checkout; returns the card token's id."""
        order = next(o for o in self.orders if o["id"] == order_id)
        token = f"token_fake{order_id[-6:]}"
        payment = self._payment(order, order["notes"])  # Checkout copies the order's notes
        payment["status"] = status
        if status == "captured":
            payment["token_id"] = token
            order["status"] = "paid"
            self.tokens.add(token)
            self.token_expiry[token] = self.now + 5 * 86_400
        return token

    def orders_with(self, receipt: str) -> int:
        return sum(1 for o in self.orders if o["receipt"] == receipt)

    # --- the API -------------------------------------------------------------------------

    def _handle(self, request: httpx.Request) -> httpx.Response:
        with self._lock:
            self.requests.append(request)
            if self.next_times_out:
                self.next_times_out = False
                raise httpx.ReadTimeout("fake timeout", request=request)
            if self.next_status is not None:
                status, self.next_status = self.next_status, None
                return _error(status, "SERVER_ERROR", "NA")
            return self._route(request)

    def _route(self, request: httpx.Request) -> httpx.Response:
        parts = request.url.path.removeprefix("/v1/").split("/")
        if request.method == "POST" and parts == ["orders"]:
            return self._create_order(json.loads(request.content))
        if request.method == "POST" and parts == ["customers"]:
            if "#" in json.loads(request.content)["name"]:
                return _error(400, "BAD_REQUEST_ERROR", "input_validation_failed")
            return httpx.Response(200, json={"id": "cust_fake000001"})
        if request.method == "POST" and parts == ["payments", "create", "recurring"]:
            return self._debit(json.loads(request.content))
        if request.method == "POST" and parts == ["payments", "create", "upi"]:
            return self._collect(json.loads(request.content))
        if request.method == "GET" and parts == ["orders"]:
            receipt = request.url.params.get("receipt")
            found = [o for o in self.orders if o["receipt"] == receipt and self.receipts_listed]
            return _collection([_listed(o) for o in found])
        if request.method == "GET" and len(parts) == 2 and parts[0] == "orders":
            order = next((o for o in self.orders if o["id"] == parts[1]), None)
            return (
                httpx.Response(200, json=order) if order else _error(400, "BAD_REQUEST_ERROR", "NA")
            )
        if request.method == "POST" and len(parts) == 3 and parts[2] == "refund":
            return self._refund(parts[1], json.loads(request.content))
        if request.method == "GET" and len(parts) == 3 and parts[2] == "refunds":
            listed = self.refunds.get(parts[1], [])
            newest = sorted(listed, key=lambda r: -listed.index(r))
            return _collection(newest[: int(request.url.params.get("count", "10"))])
        if request.method == "GET" and len(parts) == 3 and parts[2] == "payments":
            return _collection(self.payments.get(parts[1], []))
        if request.method == "GET" and len(parts) == 2 and parts[0] == "payments":
            paid = next((p for i in self.payments.values() for p in i if p["id"] == parts[1]), None)
            return (
                httpx.Response(200, json=paid) if paid else _error(400, "BAD_REQUEST_ERROR", "NA")
            )
        if request.method == "GET" and len(parts) == 2 and parts[0] == "customers":
            customer = {"id": parts[1], "email": self.EMAIL, "contact": self.CONTACT}
            return httpx.Response(200, json=customer)
        if request.method == "GET" and len(parts) == 4 and parts[2] == "tokens":
            if parts[3] not in self.token_expiry:
                return _error(400, "BAD_REQUEST_ERROR", "NA")
            return httpx.Response(
                200, json={"id": parts[3], "expired_at": self.token_expiry[parts[3]]}
            )
        return _error(404, "BAD_REQUEST_ERROR", "NA")

    def _create_order(self, body: dict[str, Any]) -> httpx.Response:
        if "notification" not in body:  # one-time UPI or a card registration: no notice
            upi_order = {
                "id": f"order_fake{len(self.orders) + 1:06d}",
                "entity": "order",
                **{k: body[k] for k in ("amount", "currency", "receipt", "notes")},
                "status": "created",
                "attempts": 0,
                "created_at": self.now + len(self.orders),
            }
            self.orders.append(upi_order)
            if self.times_out_after_creating:
                self.times_out_after_creating = False
                raise httpx.ReadTimeout("fake timeout after creating the order")
            return httpx.Response(200, json=upi_order)
        token = body["notification"].get("token_id")
        if token not in self.tokens:
            return _error(400, "BAD_REQUEST_ERROR", "input_validation_failed")
        created = self.now + len(self.orders)
        order = {
            "id": f"order_fake{len(self.orders) + 1:06d}",
            "entity": "order",
            "amount": body["amount"],
            "currency": body["currency"],
            "receipt": body["receipt"],
            "notes": body["notes"],
            "status": "created",
            "attempts": 0,
            "created_at": created,
            "notification": {
                "id": f"notification_fake{len(self.orders) + 1:06d}",
                "token_id": token,
                "payment_after": created + NOTICE_SECONDS,
                "status": "delivered",
            },
        }
        self.orders.append(order)
        if self.times_out_after_creating:
            self.times_out_after_creating = False
            raise httpx.ReadTimeout("fake timeout after creating the order")
        if token in self.failed_notices:  # sent after the answer, then marked failed
            answer = order | {"notification": order["notification"] | {"status": "pending"}}
            order["notification"]["status"] = "failed"
            return httpx.Response(200, json=answer)
        return httpx.Response(200, json=order)

    def _debit(self, body: dict[str, Any]) -> httpx.Response:
        order = next((o for o in self.orders if o["id"] == body["order_id"]), None)
        if order is None or order["notification"]["token_id"] != body["token"]:
            return _error(400, "BAD_REQUEST_ERROR", "input_validation_failed")
        if not self.notice_delivered or order["notification"]["status"] == "failed":
            return _error(400, "BAD_REQUEST_ERROR", "pre_debit_notification_failed")
        if self.now < order["notification"]["payment_after"]:
            return _error(
                400,
                "BAD_REQUEST_ERROR",
                "input_validation_failed",
                "Debit can be attempted 36 hours after sending the pre-debit notification",
            )
        if self.refuse_debits:
            return _error(400, "BAD_REQUEST_ERROR", "payment_failed")
        fault, self.debit_goes_wrong = self.debit_goes_wrong, None
        if fault == "rate limited":
            return _error(429, "BAD_REQUEST_ERROR", "NA")
        if fault == "not connected":
            raise httpx.ConnectError("fake: never connected")
        if fault == "500 attempted":
            order.update(attempts=order["attempts"] + 1, status="attempted")
        if fault in ("500 attempted", "500 silent"):
            return _error(500, "SERVER_ERROR", "NA")
        if fault == "timeout silent":
            raise httpx.ReadTimeout("fake timeout on the debit")
        payment = self._payment(order, body["notes"])
        if fault == "made but hidden":
            self.payments[order["id"]].remove(payment)
            self._hidden.append((order, payment))
            raise httpx.ReadTimeout("fake timeout after the debit")
        order["attempts"] += 1
        if fault == "answer unreadable":
            return httpx.Response(200, json={"razorpay_order_id": order["id"]})
        return httpx.Response(
            200,
            json={
                "razorpay_payment_id": payment["id"],
                "razorpay_order_id": order["id"],
                "razorpay_signature": "fake",
            },
        )

    def _collect(self, body: dict[str, Any]) -> httpx.Response:
        order = next((o for o in self.orders if o["id"] == body["order_id"]), None)
        required = ("amount", "currency", "email", "contact", "ip", "referer", "user_agent")
        if order is None or any(not body.get(k) for k in required):
            return _error(400, "BAD_REQUEST_ERROR", "input_validation_failed")
        if not 5 <= body["upi"]["expiry_time"] <= 5760:
            return _error(400, "BAD_REQUEST_ERROR", "input_validation_failed", "expiry")
        if order["status"] == "paid":
            return _error(400, "BAD_REQUEST_ERROR", "input_validation_failed", "already paid")
        if self.collect_fails_before:
            raise httpx.ReadTimeout("fake timeout before the collect")
        payment = self._payment(order, body["notes"])
        declined = body["upi"]["vpa"].startswith("failure@")
        if not self.collects_pending:
            payment["status"] = "failed" if declined else "captured"
            payment["error_code"] = "BAD_REQUEST_ERROR" if declined else None
        order["attempts"] += 1
        order["status"] = "paid" if payment["status"] == "captured" else "attempted"
        if self.collect_times_out_after:
            self.collect_times_out_after = False
            raise httpx.ReadTimeout("fake timeout after the collect")
        return httpx.Response(200, json={"razorpay_payment_id": payment["id"]})

    def lose_refunds(self) -> dict[str, list[dict[str, Any]]]:
        """Razorpay stops listing every refund, though the payments still count them."""
        lost, self.refunds = self.refunds, {}
        return lost

    def _refund(self, payment_id: str, body: dict[str, Any]) -> httpx.Response:
        payment = next(
            (p for items in self.payments.values() for p in items if p["id"] == payment_id), None
        )
        if payment is None or payment["status"] != "captured":
            return _error(400, "BAD_REQUEST_ERROR", "NA", "The payment has not been captured")
        made = self.refunds.setdefault(payment_id, [])
        left = payment["amount"] - sum(r["amount"] for r in made if r["status"] != "failed")
        if body["amount"] > left:
            return _error(
                400,
                "BAD_REQUEST_ERROR",
                "NA",
                "The refund amount provided is greater than amount captured",
            )
        refund = {
            "id": f"rfnd_fake{len(made) + 1:03d}{payment_id[-6:]}",
            "entity": "refund",
            "amount": body["amount"],
            "currency": payment["currency"],
            "payment_id": payment_id,
            "notes": body.get("notes", {}),
            "receipt": body.get("receipt"),
            "status": self.refund_status,
            "created_at": self.now,
        }
        made.append(refund)
        payment["amount_refunded"] += body["amount"]
        if self.refund_times_out_after_creating:
            self.refund_times_out_after_creating = False
            raise httpx.ReadTimeout("fake timeout after creating the refund")
        return httpx.Response(200, json=refund)

    def _payment(self, order: dict[str, Any], notes: dict[str, Any]) -> dict[str, Any]:
        items = self.payments.setdefault(order["id"], [])
        payment = {
            "id": f"pay_fake{len(items) + 1:03d}{order['id'][-6:]}",
            "entity": "payment",
            "amount": order["amount"],
            "currency": order["currency"],
            "status": "created",
            "order_id": order["id"],
            "amount_refunded": 0,
            "error_code": None,
            "notes": notes,
            "created_at": self.now + len(items),
        }
        items.append(payment)
        return payment


def _listed(order: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in order.items() if k != "notification"}


def _collection(items: list[dict[str, Any]]) -> httpx.Response:
    return httpx.Response(200, json={"entity": "collection", "count": len(items), "items": items})


def _error(status: int, code: str, reason: str, description: str = "fake") -> httpx.Response:
    error = {"code": code, "description": description, "reason": reason, "metadata": {}}
    return httpx.Response(status, json={"error": error})
