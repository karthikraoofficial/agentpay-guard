# The Postgres store's reads end in COMMIT, so a connection keeps its prepared statements

psycopg prepares a statement on the server once it has run five times on a connection, and then Postgres skips parsing and planning it. But psycopg forgets every statement prepared on a connection when it sees a `ROLLBACK` (`psycopg/_preparing.py`). A read inside SQLAlchemy's `engine.connect()` ends with exactly that, when the pool takes the connection back with its transaction still open.

The store's API-key lookup read that way once per request, so every pooled connection lost its prepared statements on every request, and Postgres parsed and planned all of a Decision's statements afresh. In the load measurements on #353, `pg_stat_statements` showed 14,480 plans for 22,759 calls. When the lookup committed instead, that fell to 1,920 plans, and plan time per ~800 Decisions fell from 1.9 s to 0.3 s.

So every read in `PostgresStore` goes through its `_read()` helper, which uses `engine.begin()` and ends in `COMMIT` (#358). A read that raises still rolls back, and losing the prepared statements then is fine. `tests/api/test_prepared_statements.py` asks for Decisions on a one-connection pool and fails if the connection has no prepared statements left.

## Considered Options

- **Make the pool commit on return** (`pool_reset_on_return="commit"`). It would cover every read, but it lives wherever an engine is created (the API, the worker, the admin commands, the tests), so one of them could quietly miss it. It also commits connections a caller left in a state it didn't mean to keep.
- **Turn off psycopg's prepared statements.** That gives up the saving instead of keeping it.
- **Change only `api_key`.** The other reads (worker sweeps, link lookups) have the same effect on the connections they use. One helper covers them all, and the comment on it says why.

## Consequences

- Don't change a store read back to `engine.connect()`: it looks harmless, and the test only covers the Decision path.
- A read-only transaction commits. For Postgres that costs the same as a rollback, since nothing was written.
