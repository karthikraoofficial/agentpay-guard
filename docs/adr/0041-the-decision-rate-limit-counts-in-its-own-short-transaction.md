# The Decision rate limit counts each request in its own short transaction

Open signups (PRD #373) put many Tenants on one deployment, so one Tenant's burst must not starve the rest. `POST /v1/decisions` now refuses a Tenant's requests beyond `AGENTPAY_DECISION_RATE_LIMIT_PER_MINUTE` (default 60,000: a safety net, far above ordinary use) with `429 RATE_LIMITED` and `Retry-After` (#385).

**Counted in Postgres.** One row per Tenant per UTC minute in `decision_windows`, bumped by one `INSERT … ON CONFLICT DO UPDATE … RETURNING count`. The count must hold across API workers, which an in-process counter can't. A new minute's first request also drops that Tenant's counters older than an hour.

**A fixed window.** It is one statement and no per-request history. It can allow up to twice the limit across a minute's edge; for a safety net that is fine. A sliding window would need a row per request.

**In its own transaction, before the Decision's.** Counting inside the Decision's transaction would hold the counter row's lock to commit and serialise the whole Tenant's Decisions, where today they queue only on the chain head lock at the end (ADR-0004, ADR-0039). Counted first and committed at once, the lock lasts one statement. The costs: one more pool checkout and one more statement per Decision (the pinned counts in `tests/api/test_statement_count.py` went up by one), and a request refused later (an unknown Mandate, say) still counted. A refused request writes no Decision, no Audit record and no idempotency entry, so its Idempotency-Key stays free; only the counter moved.

**Replays count too.** A replayed request goes through the same check first, so a client can't loop on one key to avoid the limit.

## Considered Options

- **Count in the Decision's transaction.** Rejected above: it serialises the Tenant.
- **An in-process limiter** (as the webhook test ping uses, `api/rate_window.py`). Per worker, so the limit multiplies with workers; fine for a few pings, wrong for this.
- **Redis or a gateway.** Another service to run on one free VM (ADR-0021).

## Consequences

- The default is high enough that the load test (500/s over about 50 Tenants, and a single Tenant ramped to 320/s) is never limited. The hosted demo's `.env` sets a lower limit.
- A limit that must hold exactly (billing) would need a sliding window or a token bucket, not this.
