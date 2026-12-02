"""After the load, the runner checks it broke nothing (#351): every load Tenant's Audit chain
verifies, and a sample of the Decisions it made replays byte-identical. Against a fake API
that answers as the real verify and replay endpoints do."""

import asyncio
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from loadtest.integrity import ReplaySample, check_integrity
from loadtest.targets import LoadTenant

ALPHA = LoadTenant(name="load-a", agent_key="apg_test_agent_a", tenant_key="apg_test_tenant_a")
BETA = LoadTenant(name="load-b", agent_key="apg_test_agent_b", tenant_key="apg_test_tenant_b")


def fake_api(
    chain: Callable[[str], dict[str, Any]] | None = None,
    replay: Callable[[str], tuple[int, dict[str, Any]]] | None = None,
) -> tuple[httpx.AsyncClient, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        key = request.headers["Authorization"].removeprefix("Bearer ")
        if request.url.path == "/v1/audit-chain/verify":
            body = (chain or (lambda k: {"clean": True, "record_count": 7}))(key)
            return httpx.Response(200, json={"first_broken_seq": None, **body})
        record = request.url.path.split("/")[3]
        status, body = (replay or (lambda r: (200, {"status": "identical"})))(record)
        if status != 200:
            return httpx.Response(status, json=body)
        return httpx.Response(
            200,
            json={
                "audit_record_id": record,
                "seq": 1,
                "identical": body["status"] == "identical",
                "difference": None,
                "detail": None,
                **body,
            },
        )

    client = httpx.AsyncClient(base_url="http://test", transport=httpx.MockTransport(answer))
    return client, seen


SAMPLE = [
    ReplaySample(ALPHA, "aud_a1"),
    ReplaySample(ALPHA, "aud_a2"),
    ReplaySample(BETA, "aud_b1"),
]


def check(client: httpx.AsyncClient, sample: list[ReplaySample] = SAMPLE) -> Any:
    async def go() -> Any:
        async with client:
            return await check_integrity(client, [ALPHA, BETA], sample)

    return asyncio.run(go())


def test_clean_chains_and_identical_replays_pass() -> None:
    client, seen = fake_api()

    got = check(client)

    assert got.problems == []
    assert (got.chains_checked, got.records, got.replays_checked) == (2, 14, 3)
    assert {r.headers["Authorization"] for r in seen} == {
        "Bearer apg_test_tenant_a",
        "Bearer apg_test_tenant_b",
    }  # the tenant key, which holds `manage`; never the agent key


def test_a_broken_chain_fails() -> None:
    def chain(key: str) -> dict[str, Any]:
        if key == BETA.tenant_key:
            return {"clean": False, "record_count": 9, "first_broken_seq": 4}
        return {"clean": True, "record_count": 7}

    client, _ = fake_api(chain=chain)

    [problem] = check(client).problems
    assert "load-b" in problem and "seq 4" in problem


def test_a_replay_that_differs_fails() -> None:
    client, _ = fake_api(replay=lambda r: (200, {"status": "different"}))

    problems = check(client).problems

    assert len(problems) == 3
    assert all("aud_" in p and "different" in p for p in problems)


@pytest.mark.parametrize("status", [404, 500])
def test_a_replay_the_api_refuses_fails(status: int) -> None:
    client, _ = fake_api(
        replay=lambda r: (
            (status, {"error": "x"}) if r == "aud_b1" else (200, {"status": "identical"})
        )
    )

    [problem] = check(client).problems
    assert "aud_b1" in problem and str(status) in problem


def test_a_tenant_with_no_sampled_decision_fails() -> None:
    client, _ = fake_api()

    [problem] = check(client, [ReplaySample(ALPHA, "aud_a1")]).problems
    assert "load-b" in problem


def test_problems_never_show_a_key() -> None:
    client, _ = fake_api(
        chain=lambda k: {"clean": False, "record_count": 1, "first_broken_seq": 1},
        replay=lambda r: (500, {"error": "x"}),
    )

    problems = check(client).problems

    assert problems
    assert not any("apg_test_" in p for p in problems)
