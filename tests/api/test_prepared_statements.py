"""Postgres keeps its prepared statements from one request to the next (#358)."""

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from adapters.memory.telemetry import InMemoryTelemetry
from adapters.postgres.store import PostgresStore
from api.main import create_app
from tests.api.conftest import NOW, Api, MovableClock
from tests.api.test_decisions import Pay
from tests.conftest import make_settings


def test_decisions_keep_the_connections_prepared_statements(migrated_database_url: str) -> None:
    # One pooled connection, so every request runs on the connection checked below.
    engine = create_engine(migrated_database_url, pool_size=1, max_overflow=0)
    store = PostgresStore(engine)
    clock = MovableClock(NOW)
    app = create_app(make_settings(), store=store, clock=clock, telemetry=InMemoryTelemetry())
    pay = Pay(Api(TestClient(app), store, clock))

    # psycopg prepares a statement on its sixth use on a connection, and forgets every
    # prepared statement when that connection rolls back.
    for _ in range(8):
        assert pay.ask().status_code == 200

    with engine.connect() as conn:
        prepared = conn.execute(text("select count(*) from pg_prepared_statements")).scalar_one()
    assert prepared > 0
