# Self-serve signup makes a mock-rail sandbox, and shows its keys at the first sign-in

Until now an operator made every Tenant with `api.admin create-tenant`, which needs the database. A company plugging in its Agent (PRD #373) should be able to start on its own and make a first guarded payment within minutes. So `POST /v1/console/signup {email, company}` makes a **Sandbox Tenant** (#386): its owner, a Payer with the External ref `sandbox-payer`, an Agent, the Mandate template `sandbox-default`, and a Mandate from that template on the mock rail. The company's Agent can call `guard.pay("sandbox-payer", ...)` with nothing else set up.

## Three rules that shape it

**Signup can't tell anyone who has an account.** The answer is `202` with the same body for every email. A new email gets a sandbox and a sign-in link. An email that already belongs to a Console user gets only a sign-in link, and no second Tenant. The limits count every request the same way, whether or not the email is new. So the response, the email that is sent, and the counts reveal nothing to the caller. Only the owner of the address learns anything, from the email it receives.

**Keys are shown once, after the email is proven.** A key can't be in the signup answer: that answer must be the same for an email that already has a Tenant. And a key must never be stored in the clear, so it can't wait in the database either. So the first keys are minted at the sandbox's first Console session (`POST /v1/console/session`), whose answer carries `sandbox_keys` once:

- a `decide` key bound to the sandbox's Agent (ADR-0011);
- a `consent` and `manage` key for the company's back end.

Both are test keys. A column records that they were issued, claimed in one `UPDATE`, so two sessions can't both get them. A later session gets none, and new keys come from the Console API (#387).

**A sandbox pays on the mock rail only.** The hosted deployment can reach Razorpay's test API too (ADR-0033). A sandbox's Payment is refused unless its Rail token is on the mock rail. That rule is the same `payment_refusal` check with a narrower set of rails, so it answers `409 MANDATE_NOT_PAYABLE` as any unreachable rail does. A Mandate naming another rail is refused earlier still, with `409 SANDBOX_MOCK_RAIL_ONLY`. No request a sandbox makes can cause a call to a real rail.

## The seed is one transaction

`create_sandbox` writes the Tenant, its owner and the seed together, or nothing. A second signup racing for the same email loses on the unique email and writes nothing; its caller gets the same answer and the winner's owner gets the link. Creating Payers, Agents, templates and Mandates writes no Audit record, so the seed leaves the Tenant's Audit chain empty and valid.

## Limits

- **`AGENTPAY_SIGNUPS_PER_ADDRESS_PER_HOUR` (5)**, counted per API process like the sign-in limits, answers `429 RATE_LIMITED`.
- **`AGENTPAY_SIGNUPS_PER_DAY` (100)** is counted in the store: the sandboxes made in the last 24 hours, across every API process. It answers `429 SIGNUPS_PAUSED`, and 0 closes signup.
- **One Tenant per email**, by the unique Console user email (ADR-0043).

## Idle sandboxes are disabled, never deleted

`python -m api.admin disable-idle-sandboxes` finds every sandbox made more than 30 days ago with no Decision in the last 30 days. For each one it records `disabled_at` and revokes every key at once, so each key gets `401` on its next request. Audit records are append-only, so nothing is deleted, and the Tenant's chain still verifies. We chose "no Decision" as the measure of idleness because it is what a sandbox is for, and Decisions carry a time; Audit records don't. The owner can still sign in. Re-enabling a sandbox is left for later.

## Consequences

- `tenants` gains `sandbox`, `disabled_at` and `sandbox_keys_issued_at` (migration 0039). The downgrade refuses while any sandbox exists, because forgetting which Tenants are sandboxes would let one reach a real rail.
- `POST /v1/payments` reads the Tenant's profile once more: one extra statement on that path.
- The sandbox's Consent evidence says it is a seed (`sandbox seed (#386)`): no real Payer agreed to anything, which is why only the mock rail can be charged.
- Live keys are a separate decision: ADR-0046. A sandbox's owner may mint them after accepting the live terms, and they reach no rail (#388).
