"""The tools the MCP server publishes, each one HTTP call to an existing endpoint.

None reaches a `consent` or `manage` route (ADR-0011): an Agent can ask for a Decision,
never approve one. tests/architecture/test_mcp_scopes.py resolves every tool here to
its route in the API and fails if it does.
"""

import copy
import json
from dataclasses import dataclass
from functools import cache
from importlib.resources import files
from typing import Any, Literal

IDEMPOTENCY_KEY = "idempotency_key"
# Each write tool's request body schema, generated from the API's own request models by
# `python -m api.mcp_schemas --write` and committed, so this package needs nothing from the
# server to install (#378). A test fails when it is stale.
SCHEMAS_FILE = "tool_schemas.json"

_IDEMPOTENCY_KEY_SCHEMA = {
    "type": "string",
    "minLength": 1,
    "maxLength": 255,
    "description": (
        "Pick a new unique value for each new purchase. Reuse the same value when you retry "
        "this exact call after a timeout or error, so you get the first answer back instead "
        "of a second one."
    ),
}


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    method: Literal["GET", "POST"]
    # The API route's path, exactly as FastAPI declares it, e.g. /v1/decisions/{decision_id}.
    path: str
    # A write sends a body, the API's request model, and needs an idempotency key.
    writes: bool = False
    path_params: tuple[str, ...] = ()

    def input_schema(self) -> dict[str, Any]:
        """The API's request model, so the two can't drift, plus `idempotency_key` on a
        write and the path parameters on a read. Never a Tenant id: the key names it."""
        if self.writes:
            schema = copy.deepcopy(body_schemas()[self.name])
            if IDEMPOTENCY_KEY in schema["properties"]:
                raise ValueError(f"{self.name}'s body already has an {IDEMPOTENCY_KEY}")
            schema["properties"][IDEMPOTENCY_KEY] = _IDEMPOTENCY_KEY_SCHEMA
            schema["required"] = [*schema.get("required", []), IDEMPOTENCY_KEY]
            return schema
        return {
            "type": "object",
            "properties": {p: {"type": "string", "minLength": 1} for p in self.path_params},
            "required": list(self.path_params),
            "additionalProperties": False,
        }


STEP_UP_NOTE = (
    "step_up: a person must approve this payment before you may pay. Don't pay, retry or "
    "try another way, and don't ask for a new Decision to get round it. Nothing you can call "
    "approves it: only the Payer can. Wait, then check step_up.consent_request_id with "
    "get_consent_request. Once it is approved, read the Decision with get_decision for "
    "payable_until, and pay before then."
)

TOOLS: tuple[Tool, ...] = (
    Tool(
        name="request_decision",
        description=(
            "Ask AgentPay Guard whether you may make this payment. Call it before every "
            "payment. The answer's outcome is allow (you may pay, until payable_until), "
            "step_up (a person must approve first: don't pay yet), or block (don't pay; "
            "reason_codes say why). Keep the decision_id: you need it to read the Decision "
            "again and to pay. The idempotency key makes a retry safe: reuse it when you "
            "retry the same request, and pick a new one for a new purchase."
        ),
        method="POST",
        path="/v1/decisions",
        writes=True,
    ),
    Tool(
        name="check_intent",
        description=(
            "Before request_decision, get an Intent check on what the Payer asked for: their "
            "instruction in their own words, the merchant, the cart's line items and the "
            "quoted total. Returns an intent_id (and when it expires): pass it as intent_id "
            "in request_decision, which needs it for larger payments. You won't see the "
            "check's verdict; the Decision takes it into account. The idempotency key makes a "
            "retry safe: reuse it when you retry the same check, and pick a new one for a new "
            "cart."
        ),
        method="POST",
        path="/v1/intents",
        writes=True,
    ),
    Tool(
        name="get_decision",
        description=(
            "Read a Decision you were given earlier, by its decision_id. On a step_up, "
            "consent.status shows whether the Payer has approved, declined, or not yet "
            "answered, and payable_until is set once it is approved."
        ),
        method="GET",
        path="/v1/decisions/{decision_id}",
        path_params=("decision_id",),
    ),
    Tool(
        name="get_consent_request",
        description=(
            "Check whether the Payer has answered a step_up, by the consent_request_id the "
            "step_up gave you. status is pending (not answered yet: wait and check again "
            "later), approved (read the Decision with get_decision for payable_until, then "
            "you may pay), declined or expired (don't pay), or blocked (the Mandate no "
            "longer allows the payment: don't pay). Only the Payer can approve; no tool here "
            "can."
        ),
        method="GET",
        path="/v1/consent-requests/{consent_request_id}",
        path_params=("consent_request_id",),
    ),
    Tool(
        name="create_payment",
        description=(
            "Pay a Decision you may pay: an allow, or a step_up the Payer has approved, "
            "before its payable_until. Pass only its decision_id: the amount and the payment "
            "method come from the Decision and its Mandate. A Decision is paid at most once. "
            "The answer is the Payment: keep its payment_id and follow it with get_payment. "
            "The idempotency key makes a retry safe: reuse it when you retry this payment "
            "after a timeout or error, so it is never made twice."
        ),
        method="POST",
        path="/v1/payments",
        writes=True,
    ),
    Tool(
        name="get_payment",
        description=(
            "Read a Payment you made, by its payment_id. status is scheduled (the card is "
            "debited after the Payer's pre-debit notice period: check again later), captured "
            "(paid), or failed (not paid; failure_code says why)."
        ),
        method="GET",
        path="/v1/payments/{payment_id}",
        path_params=("payment_id",),
    ),
)


@cache
def body_schemas() -> dict[str, dict[str, Any]]:
    """The committed body schema of each write tool, by tool name."""
    loaded: dict[str, dict[str, Any]] = json.loads(
        files("guard_mcp").joinpath(SCHEMAS_FILE).read_text(encoding="utf-8")
    )
    return loaded
