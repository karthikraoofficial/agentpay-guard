# Quickstart: your Agent's first guarded payment

Five minutes, from signup to a captured sandbox Payment. Your Agent asks AgentPay Guard before
it pays, and pays only what the answer allows: **allow** (pay), **step_up** (a person must
approve first) or **block** (don't pay). The sandbox runs on the mock rail, so no real money
moves.

You need one of these: Python 3.12+, Node 18+, or an MCP host such as Claude Code or Claude
Desktop.

## 1. Sign up

Open the Console at `<web app>/console` (the hosted demo:
https://agentpay-guard-bice.vercel.app/console), enter your work email and company name,
and open the sign-in link we email you. It works once, within 15 minutes.

The first session shows your sandbox, **once**. Copy what it shows:

| What | Looks like | What it's for |
| --- | --- | --- |
| Agent key | `apg_test_…` | Your Agent's key. It can only ask and pay (`decide`) and is bound to the sandbox Agent, so requests needn't name one |
| Tenant key | `apg_test_…` | Your back end's key (`consent`, `manage`): approve step-ups, register a webhook. Never give it to the Agent |
| Payer ref | `sandbox-payer` | The sandbox Payer, by your own ref. It already has an active Mandate for this Agent |

The Console's **Snippets** panel has every snippet below with your own values filled in.

## 2. Pay: pick one

### Python

```bash
pip install agentpay-guard-sdk   # not on PyPI yet: pip install /path/to/agentpay-guard/sdk/python
```

```python
from agentpay_guard import Guard, Merchant, Money

guard = Guard(api_key="<agent key>", base_url="<API URL>")
result = guard.pay("sandbox-payer", Money(1250_00, "INR"), Merchant("m_1", "FreshMart", "5411"))
print(result.status, result.outcome, result.reason_codes)  # paid allow ()
```

### TypeScript

```bash
npm install agentpay-guard-sdk   # not on npm yet: npm install /path/to/agentpay-guard/sdk/typescript
```

```ts
import { Guard, money } from "agentpay-guard-sdk";

const guard = new Guard("<agent key>", { baseUrl: "<API URL>" });
const result = await guard.pay("sandbox-payer", money(1250_00, "INR"),
  { id: "m_1", name: "FreshMart", mcc: "5411" });
console.log(result.status, result.outcome, result.reasonCodes); // paid allow []
```

### An MCP host (no code)

Remote, with Claude Code:

```bash
claude mcp add --transport http agentpay-guard <API URL>/mcp \
  --header "Authorization: Bearer <agent key>"
```

Then ask your Agent: *"Buy ₹1,250 of groceries from FreshMart (merchant m_1, MCC 5411) for
payer sandbox-payer."* It calls `request_decision`, then `create_payment`. A host that
launches a local process instead uses `agentpay-guard-mcp` over stdio; see
[Connecting an MCP host](../README.md#connecting-an-mcp-host).

Amounts are always integer minor units: `1250_00` is ₹1,250.00.

## 3. See it in the Console

The **Integration checklist** ticks off your first Decision and first Payment. The Payment
is `scheduled`, then `captured` once the mock rail settles it.

## 4. A payment a person must approve

Pay ₹6,000 instead: the sandbox's Policy pack answers **step_up**. The SDK waits, polling
the Decision, and the MCP tool's answer tells the Agent not to pay yet. The Agent can never
approve it itself: its key has no `consent` scope.

Your back end asks the Payer. Either approve with the Tenant key:

```bash
curl -X POST <API URL>/v1/consent-requests/<consent_request_id>/approve \
  -H "Authorization: Bearer <tenant key>" -H "Idempotency-Key: approve-1" \
  -H "Content-Type: application/json" \
  -d '{"attestation": {"method": "in_app_confirm", "reference": "your-ref", "captured_at": "2027-01-01T10:00:00Z"}}'
```

or mint a Consent link (`POST /v1/consent-requests/<id>/link`) and send it to the Payer, who
approves on the hosted consent screen. In the sandbox, open the link yourself. Once it is
approved, `guard.pay` makes the Payment and returns `paid`; through MCP, the Agent sees
`get_consent_request` turn `approved` and pays.

## 5. Hear about it: webhooks

Instead of polling, register one HTTPS endpoint in the Console's **Webhook endpoint** panel. Press
**Send a test ping** to check that it answers, then verify every event before trusting it:

```python
from agentpay_guard import WebhookVerificationError, verify_webhook

event = verify_webhook(raw_body, request.headers["X-AgentPay-Signature"], "<webhook secret>")
```

`consent_request.created` is your cue to ask the Payer. `payment.captured` and
`payment.failed` tell you how a Payment ended.

## What next

- **Your own Payers and Mandates:** register Payers by your own ref (`POST /v1/payers` with
  `external_ref`), and grant Mandates from a Mandate template (`POST /v1/mandates` with
  `template`). See [Using the API](../README.md#using-the-api).
- **More Agents:** add them in the Console and mint an Agent-bound key for each.
- **Going live:** an owner accepts the live terms in the Console, then mints `apg_live_` keys.
  See [Going live](../README.md#going-live).
- **How it decides:** [Design in one paragraph](../README.md#design-in-one-paragraph) and the
  [GLOSSARY](../GLOSSARY.md).
