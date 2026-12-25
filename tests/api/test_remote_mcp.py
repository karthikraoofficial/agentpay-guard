"""The remote MCP endpoint at /mcp (#379, ADR-0044): what it answers before any tool
runs. The tool tests themselves run over it in tests/mcp/ (see its conftest)."""

from typing import Any

import pytest

from core.domain.parties import ALL_SCOPES, ApiKeyScope
from tests.api.conftest import Api
from tests.api.test_decisions import Pay

ACCEPT = {"Accept": "application/json, text/event-stream"}


def rpc(method: str, params: dict[str, Any] | None = None, id_: int = 1) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": id_, "method": method, "params": params or {}}


def initialize() -> dict[str, Any]:
    return rpc(
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "0"},
        },
    )


def post(api: Api, headers: dict[str, str], body: dict[str, Any]) -> Any:
    return api.client.post("/mcp", headers=headers | ACCEPT, json=body)


def decide_key(api: Api, pay: Pay) -> dict[str, str]:
    return api.new_key(pay.tenant_id(), {"decide"})


def test_a_decide_only_key_initializes(api: Api) -> None:
    pay = Pay(api)

    response = post(api, decide_key(api, pay), initialize())

    assert response.status_code == 200
    result = response.json()["result"]
    assert result["serverInfo"]["name"] == "agentpay-guard"
    assert "Nothing here can approve a step_up" in result["instructions"]


def test_no_key_is_401(api: Api) -> None:
    response = post(api, {}, initialize())

    assert response.status_code == 401
    assert response.json()["code"] == "UNAUTHENTICATED"


def test_an_unknown_key_is_401(api: Api) -> None:
    response = post(api, {"Authorization": "Bearer apg_test_not-a-real-key"}, initialize())

    assert response.status_code == 401
    assert response.json()["code"] == "UNAUTHENTICATED"
    assert "apg_test_not-a-real-key" not in response.text


@pytest.mark.parametrize(
    "scopes",
    [{"consent"}, {"manage"}, {"decide", "consent"}, {"decide", "manage"}, ALL_SCOPES],
    ids=["consent", "manage", "decide+consent", "decide+manage", "all-scopes"],
)
def test_a_key_with_more_than_decide_is_refused_at_connect(
    api: Api, scopes: set[ApiKeyScope]
) -> None:
    pay = Pay(api)
    headers = api.new_key(pay.tenant_id(), scopes)

    response = post(api, headers, initialize())

    assert response.status_code == 403
    body = response.json()
    assert body["code"] == "MCP_KEY_TOO_WIDE"
    assert "--scopes decide" in body["detail"]
    assert headers["Authorization"].removeprefix("Bearer ") not in response.text


def test_a_wide_key_cant_call_a_tool_without_initializing_either(api: Api) -> None:
    pay = Pay(api)
    call = rpc("tools/call", {"name": "request_decision", "arguments": {}})

    response = post(api, pay.tenant, call)

    assert response.status_code == 403
    assert response.json()["code"] == "MCP_KEY_TOO_WIDE"


def test_a_revoked_key_stops_working_at_once(api: Api) -> None:
    pay = Pay(api)
    headers = decide_key(api, pay)
    assert post(api, headers, initialize()).status_code == 200
    prefix = api.client.get("/v1/api-keys/self", headers=headers).json()["key_prefix"]

    assert api.post(f"/v1/api-keys/{prefix}/revoke", pay.tenant).status_code == 200

    response = post(api, headers, rpc("tools/list", id_=2))
    assert response.status_code == 401
    assert response.json()["code"] == "UNAUTHENTICATED"


def test_a_tool_call_runs_with_the_callers_key(api: Api) -> None:
    pay = Pay(api)
    headers = decide_key(api, pay)
    arguments = {
        "mandate_id": pay.mandate_id,
        "agent_id": pay.agent_ids[0],
        "amount": {"minor": 1_250_00, "currency": "INR"},
        "merchant": {"id": "m_1", "name": "FreshMart", "mcc": "5411"},
        "idempotency_key": "remote-1",
    }

    response = post(
        api, headers, rpc("tools/call", {"name": "request_decision", "arguments": arguments})
    )

    assert response.status_code == 200
    decision = response.json()["result"]["structuredContent"]
    assert decision["outcome"] == "allow"
    # Another Tenant's decide key can't read it: the call ran as this Tenant.
    other = Pay(api, "globex")
    lookup = {"name": "get_decision", "arguments": {"decision_id": decision["decision_id"]}}
    read = post(api, decide_key(api, other), rpc("tools/call", lookup))
    assert read.json()["result"]["isError"] is True


def test_no_tool_approves_a_step_up(api: Api) -> None:
    pay = Pay(api)

    tools = post(api, decide_key(api, pay), rpc("tools/list")).json()["result"]["tools"]

    # Each tool's route is checked against the consent and manage scopes in
    # tests/architecture/test_mcp_scopes.py; this is the list a remote Agent sees.
    assert {t["name"] for t in tools} == {
        "request_decision",
        "check_intent",
        "get_decision",
        "get_consent_request",
        "create_payment",
        "get_payment",
    }


def test_browsers_get_no_cors_at_mcp(api: Api) -> None:
    pay = Pay(api)
    origin = "http://localhost:3000"  # the default web origin, which links get CORS for

    response = api.client.post(
        "/mcp", headers=decide_key(api, pay) | ACCEPT | {"Origin": origin}, json=initialize()
    )

    assert "access-control-allow-origin" not in response.headers
