"""One POST /v1/decisions runs a pinned number of SQL statements (#359)."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, event

from adapters.memory.telemetry import InMemoryTelemetry
from adapters.postgres.store import PostgresStore
from api.main import create_app
from tests.api.conftest import NOW, Api, MovableClock
from tests.api.test_decisions import Pay
from tests.conftest import make_settings

# The ceiling for each outcome. Lower it when a Decision gets cheaper; never raise it
# without a reason. #385 raised both by one: the per-Tenant rate limit counts each request
# in its own short transaction (ADR-0041), one upsert.
ALLOW_STATEMENTS = 12
STEP_UP_STATEMENTS = 15


class Counter:
    def __init__(self, engine: Engine) -> None:
        self.statements: list[str] = []
        event.listen(engine, "before_cursor_execute", self._on)

    def _on(self, conn, cursor, statement, *_rest):  # type: ignore[no-untyped-def]
        self.statements.append(statement)


@pytest.fixture
def counted(migrated_database_url: str) -> Iterator[tuple[Pay, Counter]]:
    engine = create_engine(migrated_database_url)
    store = PostgresStore(engine)
    clock = MovableClock(NOW)
    app = create_app(make_settings(), store=store, clock=clock, telemetry=InMemoryTelemetry())
    pay = Pay(Api(TestClient(app), store, clock))
    pay.ask()  # warm: the first request may read the pack or the key cache
    yield pay, Counter(engine)
    engine.dispose()


def test_an_allow_runs_no_more_than_the_pinned_statements(counted: tuple[Pay, Counter]) -> None:
    pay, counter = counted

    body = pay.ask().json()

    assert body["outcome"] == "allow"
    assert len(counter.statements) <= ALLOW_STATEMENTS, len(counter.statements)


def test_a_step_up_runs_no_more_than_the_pinned_statements(counted: tuple[Pay, Counter]) -> None:
    pay, counter = counted

    body = pay.ask(amount={"minor": 6_000_00, "currency": "INR"}).json()

    assert body["outcome"] == "step_up", body
    assert len(counter.statements) <= STEP_UP_STATEMENTS, len(counter.statements)


def test_an_allow_by_payer_ref_costs_one_statement_more(counted: tuple[Pay, Counter]) -> None:
    """The ref is resolved by one extra lookup (#376, ADR-0042)."""
    from tests.api.test_payer_ref_decisions import ask_ref, grant, with_ref

    pay, counter = counted
    grant(pay, with_ref(pay))
    counter.statements.clear()

    body = ask_ref(pay).json()

    assert body["outcome"] == "allow"
    assert len(counter.statements) <= ALLOW_STATEMENTS + 1, len(counter.statements)
