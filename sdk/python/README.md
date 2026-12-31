# agentpay-guard-sdk

Ask AgentPay Guard before your agent pays, and pay only what the answer allows. It depends
only on `httpx`.

```python
from agentpay_guard import Guard, Merchant, Money

guard = Guard(api_key="apg_test_...", base_url="https://your-guard.example.com")

result = guard.pay(
    payer_ref="cust-1001",  # your own id for the Payer (an External ref)
    amount=Money(1250_00, "INR"),  # integer minor units, never a float
    merchant=Merchant("m_1", "FreshMart", "5411"),
    instruction="Buy my usual groceries",  # optional: an Intent check on what they asked for
)
print(result.status, result.reason_codes)  # paid | pending | declined | expired | blocked
```

`pay` checks the Intent (when you give an `instruction`), asks for a Decision, waits for the
Payer on a step-up (polling for up to `max_wait` seconds, 300 by default), and creates the
Payment only for an allow or an approved step-up. If the wait runs out the result is
`pending`: call `guard.resume(result.decision_id)` later.

## Safe to retry

Pass the same `idempotency_key` when you retry a purchase after a timeout. The Intent, the
Decision and the Payment each reuse a key derived from it, and the Payment's key is the
Decision's id, so a purchase is charged at most once however many times you retry.

## The key

Use a key with only the `decide` scope (`create-key --scopes decide`, optionally `--agent
<agent_id>` to bind it to one Agent so you needn't send `agent_id`). The first call checks
this and raises `KeyTooWideError` for a wider key: a key that could also resolve consent
would let a prompt-injected agent approve its own step-up. The SDK has no call to approve or
decline a Consent request.

## Webhooks

```python
from agentpay_guard import verify_webhook, WebhookVerificationError

try:
    event = verify_webhook(raw_body, request.headers["X-AgentPay-Signature"], secret)
except WebhookVerificationError:
    return 400
```

Pass the raw request body bytes, before any JSON parsing. A wrong signature, a tampered body
and a timestamp more than `tolerance` (300) seconds old are all refused.

## As an agent tool

`examples/claude_agent_sdk.py` and `examples/openai_agents.py` wrap `pay` as a tool.

## Build

`uv build` here makes the wheel. A Release tag, `sdk-py-v<version>`, publishes it to PyPI after the maintainer approves; see `docs/releasing.md` in the repository. Changes are listed in `CHANGELOG.md`.
