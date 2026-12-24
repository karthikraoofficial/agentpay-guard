"""The load runner end to end, at a tiny rate (#350): against the real app served on a local
port with Postgres, it sets up its own Tenants, Agents, Payers and Mandates over HTTP, sends
Decisions open-loop, and reports. A test of the runner, not of the server's throughput:
the real load run is by hand (`uv run python -m loadtest`)."""

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import create_engine

from adapters.memory.model_gateway import ScriptedGateway
from adapters.postgres.store import PostgresStore
from adapters.system_clock import SystemClock
from api.admin import create_tenant
from api.main import create_app
from loadtest.__main__ import load
from loadtest.report import Run, RunSetup
from loadtest.targets import LoadTenant
from tests.conftest import make_settings
from tests.perf.test_latency import _served

pytestmark = pytest.mark.perf


@pytest.fixture
def served(migrated_database_url: str) -> Iterator[tuple[str, PostgresStore]]:
    store = PostgresStore(create_engine(migrated_database_url, pool_size=8))
    app = create_app(make_settings(), store=store, clock=SystemClock(), gateway=ScriptedGateway())
    with _served(app) as base_url:
        yield base_url, store


def test_the_runner_sets_up_sends_and_reports(served: tuple[str, PostgresStore]) -> None:
    base_url, store = served
    lines: list[str] = []

    def make_tenant(name: str) -> LoadTenant:
        _, agent_key, tenant_key = create_tenant(store, name, live=False, clock=SystemClock())
        return LoadTenant(name=name, agent_key=agent_key, tenant_key=tenant_key)

    code = asyncio.run(
        load(
            base_url,
            rate=20,
            duration=2,
            warmup=0.5,
            tenants=2,
            mandates=2,
            make_tenant=make_tenant,
            out=lines.append,
            budget_ms=5_000,  # a smoke test, on a shared machine: the runner, not the server
            ceiling_steps=(2, 4),
            ceiling_step_seconds=1,
        )
    )

    text = "\n".join(lines)
    assert code == 0, text
    assert "p95" in text and "achieved" in text
    assert "allow" in text and "step_up" in text
    assert "3 Audit chain(s) verified" in text and "6 Decision(s) replayed" in text
    assert "single-Tenant ceiling (no pass or fail): highest step held 4/s" in text
    assert "every chain clean and every replay identical" in text
    assert "apg_test_" not in text  # keys are never printed


def test_a_remote_base_url_sends_nothing() -> None:
    made: list[Any] = []

    def make_tenant(name: str) -> LoadTenant:
        made.append(name)
        raise AssertionError("no Tenant may be made for a remote URL")

    with pytest.raises(ValueError, match="local"):
        asyncio.run(
            load(
                "https://api.129-159-239-74.sslip.io",
                rate=1,
                duration=1,
                warmup=0,
                tenants=1,
                mandates=1,
                make_tenant=make_tenant,
                out=print,
            )
        )
    assert made == []


def test_the_runner_hands_back_the_run_it_measured(served: tuple[str, PostgresStore]) -> None:
    base_url, store = served
    runs: list[Run] = []

    def make_tenant(name: str) -> LoadTenant:
        _, agent_key, tenant_key = create_tenant(store, name, live=False, clock=SystemClock())
        return LoadTenant(name=name, agent_key=agent_key, tenant_key=tenant_key)

    code = asyncio.run(
        load(
            base_url,
            rate=20,
            duration=2,
            warmup=0.5,
            tenants=2,
            mandates=2,
            make_tenant=make_tenant,
            out=lambda _: None,
            budget_ms=5_000,
            setup=RunSetup(
                date="2026-12-24",
                commit="abc1234",
                host_cpus=4,
                host="test host",
                api_workers=1,
                db_pool="test pool",
            ),
            record=runs.append,
        )
    )

    assert code == 0 and len(runs) == 1
    run = runs[0]
    assert (run.rate, run.tenants, run.mandates_per_tenant, run.api_workers) == (20, 2, 2, 1)
    assert run.passed and run.errors == 0 and run.count > 0
    assert "2 Audit chain(s) verified" in run.integrity
