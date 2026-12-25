# The server picks the Mandate for a `payer_ref`, and refuses when it would have to guess

A Decision or Intent request names its Mandate by `mandate_id`, or by `payer_ref`, the company's own reference for the Payer (an External ref, #374). Exactly one of the two is sent. This lets an integrator keep no table of Mandate ids.

With a `payer_ref` the API picks, before the engine runs, the Mandates of that Payer that are **active now** (not revoked, `valid_from <= now < expires_at`), **list the requesting Agent**, and are **in the request's currency**.

- None: `404 MANDATE_NOT_FOUND`. A ref that names no Payer in this Tenant answers the same, so the answer doesn't confirm which refs exist.
- Exactly one: it is the Mandate. The request is then completed with its `mandate_id` and handled as any other.
- Several: `409 MANDATE_AMBIGUOUS`, listing up to five ids. The caller sends `mandate_id`.

## Why it refuses to guess

Two Mandates can both fit: a food Mandate and a travel Mandate for one Agent, say. Picking "the newest" or "the tightest" would choose how much a Payer's money may be spent on without the Payer or the Tenant saying so, and a change in one Mandate would silently move payments to another. A refusal costs one retry with an id; a wrong guess spends under the wrong terms.

## What does not change

The engine, the policy packs and the goldens never see a `payer_ref`. The API builds the full `AgentPaymentRequest`, with the resolved `mandate_id`, and the Audit record stores that, so replay is byte-identical and a Decision by ref replays like any other. The idempotency fingerprint is of the request as sent, so a retry that sends the same ref gets the stored answer even if the set of Mandates changed in between.

## Cost

The lookup is one SQL statement (a join of Payers and Mandates), run inside the Decision's own transaction, so a Decision by ref is one statement more than one by id. Decisions by id are unchanged. Resolution is not locked: the Mandate it picks is then locked as usual, and if it was revoked in between, the Decision blocks with `MANDATE_REVOKED`.
