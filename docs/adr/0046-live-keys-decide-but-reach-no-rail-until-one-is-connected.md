# Live keys decide but reach no rail until one is connected

An owner can mint an `apg_live_` key from the Console (#388), self-serve, as the plug-and-play PRD (#373) asks. Before the first one, an owner accepts the live terms. The terms restate the ADR-0005 liability boundary: the Tenant attests Payer consent, and the loss from a false attestation is the Tenant's. Each version of the terms text is fixed once released, like a Policy pack. A test pins the hash of every released version, and new terms are a new version. The acceptance records the version, the hash of the text, the user and the time. The first acceptance of a version stands, and acceptances are never updated or deleted. The accept request names the version the owner read, so terms that changed in between are never accepted unseen (`409 LIVE_TERMS_OUTDATED`).

A live key can decide. Every request signed with one that would reach a rail is refused with `409 TENANT_RAIL_NOT_CONNECTED`: `POST /v1/payments`, `POST /v1/payments/{id}/upi-collect` and `POST /v1/payments/{id}/refunds`. The reason is that this deployment reaches only the mock rail and the Razorpay test rail (only `rzp_test_` keys are accepted, ADR-0012). A live key's payment there would move pretend money under a live label. The check reads only the signing key, after authentication and before anything is read or written. So the refusal writes nothing, not even the Idempotency-Key, and the Decision stays free to be paid with a test key.

## Considered options

- **Refuse live keys at decide too.** Rejected. Deciding moves no money, and a company can prove its integration against real traffic shapes with live keys before a rail is connected.
- **Tie the refusal to the Decision rather than the key**, by recording on each Decision which kind of key made it. Rejected for now. It changes the Decision record and its replay for a boundary that a connected-rail check will replace.
- **Keep sandbox Tenants on test keys only** (ADR-0045 as first written). Rejected. Every self-serve Tenant is a sandbox, so self-serve live keys would be impossible. A sandbox still pays on the mock rail only, and its live keys reach no rail at all.

## Consequences

- This applies to every live key, including those an operator mints with `python -m api.admin create-tenant` or `create-key` under `AGENTPAY_ENV=production`. An operator's keys are not gated by the terms: the operator's own agreement with the Tenant covers that.
- Connecting a live rail for a Tenant is a later PRD. It replaces this blanket refusal with a check for that Tenant's connected rail.
