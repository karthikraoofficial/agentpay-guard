"""A synchronous client for the Agent-facing endpoints, and `Guard.pay`.

The client holds a `decide` key and nothing else. It has no way to approve, decline or
otherwise resolve a Consent request: that belongs to the Payer and the Tenant's back end.
"""

import time
import uuid
from collections.abc import Callable
from typing import Any

import httpx

from agentpay_guard.errors import GuardError, KeyTooWideError
from agentpay_guard.models import LineItem, Merchant, Money, PayResult

DEFAULT_BASE_URL = "https://api.agentpay.example"
_WAITING = "pending"


class Guard:
    """Ask before paying, and pay only what the answer allows.

    >>> guard = Guard(api_key="apg_test_...", base_url="https://guard.example.com")
    >>> result = guard.pay("cust-1001", Money(1250_00, "INR"), Merchant("m_1", "FreshMart", "5411"))
    >>> result.paid, result.reason_codes
    """

    def __init__(
        self,
        api_key: str,
        base_url: str = DEFAULT_BASE_URL,
        *,
        http: httpx.Client | None = None,
        timeout: float = 10.0,
        poll_interval: float = 2.0,
        max_wait: float = 300.0,
        sleep: Callable[[float], None] = time.sleep,
        agent_id: str | None = None,
        allow_wide_key: bool = False,
    ) -> None:
        """`max_wait` bounds how long `pay` waits for an approval. `agent_id` is only needed
        for a key that isn't bound to one Agent. `http` and `sleep` are for tests."""
        self._http = http or httpx.Client(base_url=base_url, timeout=timeout)
        self._key = api_key
        self._poll_interval = poll_interval
        self._max_wait = max_wait
        self._sleep = sleep
        self._agent_id = agent_id
        self._allow_wide_key = allow_wide_key
        self._key_checked = False

    # -- raw calls ----------------------------------------------------------------

    def _call(
        self, method: str, path: str, *, key: str | None = None, body: dict[str, Any] | None = None
    ) -> httpx.Response:
        headers = {"Authorization": f"Bearer {self._key}"}
        if key is not None:
            headers["Idempotency-Key"] = key
        response = self._http.request(method, path, headers=headers, json=body)
        if response.status_code >= 400:
            problem = _problem(response)
            raise GuardError(response.status_code, problem["code"], problem["detail"])
        return response

    def check_key(self) -> list[str]:
        """The scopes of the key; raises KeyTooWideError unless it holds only `decide`."""
        scopes: list[str] = self._call("GET", "/v1/api-keys/self").json()["scopes"]
        if scopes != ["decide"] and not self._allow_wide_key:
            raise KeyTooWideError(
                f"This key holds {scopes}. An Agent's key must hold only `decide`: make one "
                "with `create-key --scopes decide`."
            )
        self._key_checked = True
        return scopes

    def check_intent(
        self,
        payer_ref: str,
        instruction: str,
        merchant: Merchant,
        line_items: list[LineItem],
        quoted_total: Money,
        *,
        idempotency_key: str,
    ) -> dict[str, Any]:
        body = self._with_party(
            {
                "payer_ref": payer_ref,
                "payer_instruction": instruction,
                "merchant": merchant.to_json(),
                "line_items": [i.to_json() for i in line_items],
                "quoted_total": quoted_total.to_json(),
            }
        )
        result: dict[str, Any] = self._call(
            "POST", "/v1/intents", key=idempotency_key, body=body
        ).json()
        return result

    def request_decision(
        self,
        payer_ref: str,
        amount: Money,
        merchant: Merchant,
        *,
        idempotency_key: str,
        intent_id: str | None = None,
        line_items: list[LineItem] | None = None,
        agent_reasoning: str | None = None,
    ) -> dict[str, Any]:
        body = self._with_party(
            {"payer_ref": payer_ref, "amount": amount.to_json(), "merchant": merchant.to_json()}
        )
        if intent_id is not None:
            body["intent_id"] = intent_id
        if line_items:
            body["line_items"] = [i.to_json() for i in line_items]
        if agent_reasoning:
            body["agent_reasoning"] = agent_reasoning
        result: dict[str, Any] = self._call(
            "POST", "/v1/decisions", key=idempotency_key, body=body
        ).json()
        return result

    def get_decision(self, decision_id: str) -> dict[str, Any]:
        result: dict[str, Any] = self._call("GET", f"/v1/decisions/{decision_id}").json()
        return result

    def create_payment(self, decision_id: str) -> dict[str, Any]:
        """Pay a Decision. The idempotency key is the Decision's own id, so however often
        this is called, or retried after a timeout, the Decision is charged at most once."""
        result: dict[str, Any] = self._call(
            "POST", "/v1/payments", key=f"pay-{decision_id}", body={"decision_id": decision_id}
        ).json()
        return result

    def _with_party(self, body: dict[str, Any]) -> dict[str, Any]:
        if self._agent_id is not None:
            body["agent_id"] = self._agent_id
        return body

    # -- the whole flow -----------------------------------------------------------

    def pay(
        self,
        payer_ref: str,
        amount: Money,
        merchant: Merchant,
        instruction: str | None = None,
        cart: list[LineItem] | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> PayResult:
        """Check the Intent (if `instruction` is given), ask for a Decision, wait for an
        approval on a step_up, then pay. Pays only an allow or an approved step_up.

        Pass the same `idempotency_key` when you retry a purchase after a failure: it makes
        the retry find the same Intent, Decision and Payment instead of making new ones.
        Without one, each call is a new purchase.
        """
        if not self._key_checked:
            self.check_key()
        key = idempotency_key or f"sdk-{uuid.uuid4().hex}"
        intent_id: str | None = None
        items = cart or [LineItem(merchant.name, 1, amount)]
        if instruction is not None:
            intent_id = self.check_intent(
                payer_ref,
                instruction,
                merchant,
                items,
                Money(sum(i.quantity * i.unit_amount.minor for i in items), amount.currency),
                idempotency_key=f"{key}:intent",
            )["intent_id"]
        decision = self.request_decision(
            payer_ref,
            amount,
            merchant,
            idempotency_key=f"{key}:decision",
            intent_id=intent_id,
            line_items=cart,
        )
        return self._settle(decision, intent_id)

    def resume(self, decision_id: str) -> PayResult:
        """Carry on a purchase `pay` left `pending`: wait again for the approval, then pay."""
        return self._settle(self.get_decision(decision_id), None)

    def _settle(self, decision: dict[str, Any], intent_id: str | None) -> PayResult:
        reasons = tuple(decision["reason_codes"])
        outcome: str = decision["outcome"]
        decision_id: str = decision["decision_id"]

        def result(status: Any, **more: Any) -> PayResult:
            return PayResult(status, outcome, reasons, decision_id, intent_id=intent_id, **more)

        if outcome == "block":
            return result("blocked")
        if outcome == "step_up":
            decision = self._await_approval(decision)
            consent = decision["consent"]["status"]
            if consent == _WAITING:
                return result("pending")
            if consent in ("declined", "expired"):
                return result(consent)
            if consent != "approved":  # blocked on approval: the Mandate no longer permits it
                return PayResult(
                    "blocked",
                    outcome,
                    tuple(decision["consent"]["reason_codes"] or reasons),
                    decision_id,
                    intent_id=intent_id,
                )
        payment = self.create_payment(decision_id)
        return result("paid", payment_id=payment["payment_id"], payment_status=payment["status"])

    def _await_approval(self, decision: dict[str, Any]) -> dict[str, Any]:
        """Poll until the Payer answers or `max_wait` passes. Time is counted in sleeps, so
        it never depends on the wall clock."""
        waited = 0.0
        while decision["consent"]["status"] == _WAITING and waited < self._max_wait:
            self._sleep(self._poll_interval)
            waited += self._poll_interval
            decision = self.get_decision(decision["decision_id"])
        return decision


def _problem(response: httpx.Response) -> dict[str, str]:
    try:
        body = response.json()
        return {"code": str(body["code"]), "detail": str(body.get("detail", ""))}
    except (ValueError, KeyError, TypeError):
        return {"code": "HTTP_ERROR", "detail": response.text[:200]}
