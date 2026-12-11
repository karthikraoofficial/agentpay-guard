# One statement reads a Decision's history, and one locks the chain head

A Decision ran about 15 SQL statements, and each costs Python time in SQLAlchemy and psycopg plus a round trip (#359, from the measurements on #353). Two groups collapse without changing an answer.

**The history reads.** The month's spend (two sums: allowed Decisions, approved step_ups), Velocity's Decision count and the New merchant check each read a Mandate's or Payer's past Decisions. `TenantTransaction.decision_history()` runs them as one `SELECT` of scalar subqueries, and asks only for the parts the pack uses (a part not asked for comes back `None`). It runs inside the Mandate lock, as the separate reads did, so a Mandate's Decisions stay serialised and the Signals are the ones recorded in the Audit record. `allowed_spend()` stays, for the consent route, and is now one statement too. `count_decisions()` and `has_allowed_payment_to()` are gone from the port; nothing else called them.

**The chain head lock.** `lock_chain_head()` was an `INSERT … ON CONFLICT DO NOTHING` then a `SELECT … FOR UPDATE`. It is now one `INSERT … ON CONFLICT (tenant_id) DO UPDATE SET tenant_id = excluded.tenant_id RETURNING seq, record_hash`. The no-op update takes the row lock, held to commit as before, and `RETURNING` gives the row it locked. The cost is that a Decision now writes the head row twice (the no-op, then the real move in `append_audit_record`) where it wrote it once. Both are in one transaction, so the second is a heap-only update of the same page.

`tests/api/test_statement_count.py` counts the statements one `POST /v1/decisions` runs, for an allow and for a step_up, and fails if either rises. Lower the ceilings when a Decision gets cheaper; never raise them.

## Considered Options

- **Keep `SELECT … FOR UPDATE` after the insert, and fold only the history reads.** Saves less, and the head lock is on every write path (Refunds, Voids, Disputes, resolutions), not just Decisions.
- **Lock the chain head with `pg_advisory_xact_lock`.** One statement, but it locks a hash of the Tenant id rather than the row the chain is stored in, so nothing ties the lock to the head row `append_audit_record` checks.

## Consequences

- A new Signal that reads past Decisions goes into `decision_history()`, not into a statement of its own, or the count test fails.
- `lock_chain_head()` leaves a dead tuple per call, which autovacuum already handles for the head row.
