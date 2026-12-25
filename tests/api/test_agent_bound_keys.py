"""A key can be bound to one Agent (#375): its requests need no agent_id, and a different one
is refused. Any key can be revoked by its prefix, and a revoked key stops working at once."""

from typing import Any

from adapters.memory.clock import FixedClock
from api.admin import create_key
from core.domain.parties import AgentId
from tests.api.conftest import NOW, Api
from tests.api.test_decisions import Pay
from tests.api.test_intents import Intents, cart
from tests.api.test_tenants_payers_agents import assert_problem


def bound_headers(pay: Pay, agent_id: str, *scopes: Any) -> dict[str, str]:
    key = create_key(
        pay.api.store,
        pay.tenant_id(),
        frozenset(scopes or {"decide"}),
        live=False,
        clock=FixedClock(NOW),
        agent_id=AgentId(agent_id),
    )
    assert key is not None
    return {"Authorization": f"Bearer {key}"}


def ask(pay: Pay, headers: dict[str, str], **body: Any):  # type: ignore[no-untyped-def]
    request = {
        "mandate_id": pay.mandate_id,
        "amount": {"minor": 1_250_00, "currency": "INR"},
        "merchant": {"id": "m_1", "name": "FreshMart", "mcc": "5411"},
    } | body
    return pay.api.post("/v1/decisions", headers, request)


def test_a_bound_key_decides_without_naming_its_agent(api: Api) -> None:
    pay = Pay(api)
    headers = bound_headers(pay, pay.agent_ids[0])

    answer = ask(pay, headers)

    assert answer.status_code == 200 and answer.json()["outcome"] == "allow"
    with api.store.transaction(pay.tenant_id()) as tx:
        decision = tx.get_decision(answer.json()["decision_id"])
    assert decision is not None and decision.agent_id == pay.agent_ids[0]


def test_a_bound_key_may_still_name_its_own_agent(api: Api) -> None:
    pay = Pay(api)
    headers = bound_headers(pay, pay.agent_ids[0])

    assert ask(pay, headers, agent_id=pay.agent_ids[0]).status_code == 200


def test_a_bound_key_cannot_decide_for_another_agent(api: Api) -> None:
    pay = Pay(api)
    other = api.post("/v1/agents", pay.tenant, {"name": "Other"}).json()["agent_id"]
    headers = bound_headers(pay, pay.agent_ids[0])

    refused = ask(pay, headers, agent_id=other)

    assert_problem(refused, 403, "AGENT_KEY_MISMATCH")
    with api.store.transaction(pay.tenant_id()) as tx:
        assert tx.read_audit_chain()[0] == []  # nothing was decided


def test_an_unbound_key_still_needs_an_agent_id(api: Api) -> None:
    pay = Pay(api)

    refused = ask(pay, pay.tenant)

    assert_problem(refused, 422, "AGENT_ID_REQUIRED")


def test_a_bound_key_checks_an_intent_without_naming_its_agent(api: Api) -> None:
    intents = Intents(api)
    headers = bound_headers(intents, intents.agent_ids[0])
    body = {"mandate_id": intents.mandate_id} | cart()

    created = api.post("/v1/intents", headers, body)
    other = api.post("/v1/agents", intents.tenant, {"name": "Other"}).json()["agent_id"]
    mismatch = api.post("/v1/intents", headers, body | {"agent_id": other})
    unbound = api.post("/v1/intents", intents.tenant, body)

    assert created.status_code == 201
    assert_problem(mismatch, 403, "AGENT_KEY_MISMATCH")
    assert_problem(unbound, 422, "AGENT_ID_REQUIRED")


def test_a_key_is_bound_to_an_agent_of_its_own_tenant_only(api: Api) -> None:
    pay = Pay(api)
    stranger = Pay(api, "other-co")

    key = create_key(
        api.store,
        pay.tenant_id(),
        frozenset({"decide"}),
        live=False,
        clock=FixedClock(NOW),
        agent_id=AgentId(stranger.agent_ids[0]),
    )

    assert key is None


def test_self_shows_the_binding(api: Api) -> None:
    pay = Pay(api)
    headers = bound_headers(pay, pay.agent_ids[0])

    bound = api.client.get("/v1/api-keys/self", headers=headers).json()
    unbound = api.client.get("/v1/api-keys/self", headers=pay.tenant).json()

    assert bound["agent_id"] == pay.agent_ids[0]
    assert unbound["agent_id"] is None


def test_a_revoked_key_gets_401_at_once(api: Api) -> None:
    pay = Pay(api)
    headers = bound_headers(pay, pay.agent_ids[0])
    prefix = api.client.get("/v1/api-keys/self", headers=headers).json()["key_prefix"]

    revoked = api.post(f"/v1/api-keys/{prefix}/revoke", pay.tenant)

    assert revoked.status_code == 200
    assert revoked.json()["key_prefix"] == prefix and revoked.json()["revoked_at"]
    assert_problem(ask(pay, headers), 401, "UNAUTHENTICATED")
    assert api.client.get("/v1/api-keys/self", headers=headers).status_code == 401
    assert api.client.get("/v1/api-keys/self", headers=pay.tenant).status_code == 200


def test_revoking_twice_answers_the_same(api: Api) -> None:
    pay = Pay(api)
    headers = bound_headers(pay, pay.agent_ids[0])
    prefix = api.client.get("/v1/api-keys/self", headers=headers).json()["key_prefix"]

    first = api.post(f"/v1/api-keys/{prefix}/revoke", pay.tenant)
    again = api.post(f"/v1/api-keys/{prefix}/revoke", pay.tenant)

    assert again.status_code == 200 and again.json() == first.json()


def test_a_key_may_revoke_itself(api: Api) -> None:
    pay = Pay(api)
    tenant = api.tenant_of(pay.tenant)
    own = api.new_key(tenant, {"manage"})
    prefix = api.client.get("/v1/api-keys/self", headers=own).json()["key_prefix"]

    assert api.post(f"/v1/api-keys/{prefix}/revoke", own).status_code == 200
    assert api.client.get("/v1/api-keys/self", headers=own).status_code == 401


def test_revoking_needs_manage_and_stays_inside_the_tenant(api: Api) -> None:
    pay = Pay(api)
    other = Pay(api, "other-co")
    prefix = api.client.get("/v1/api-keys/self", headers=pay.tenant).json()["key_prefix"]
    decide_only = api.new_key(api.tenant_of(pay.tenant), {"decide"})

    assert api.post(f"/v1/api-keys/{prefix}/revoke", decide_only).status_code == 403
    assert_problem(
        api.post(f"/v1/api-keys/{prefix}/revoke", other.tenant), 404, "API_KEY_NOT_FOUND"
    )
    assert api.client.get("/v1/api-keys/self", headers=pay.tenant).status_code == 200


def test_the_wire_model_has_the_requests_fields_and_only_agent_id_is_optional() -> None:
    from core.domain.decisions import AgentPaymentRequest, DecisionCreate

    wire, full = DecisionCreate.model_fields, AgentPaymentRequest.model_fields
    assert [n for n in wire if n != "payer_ref"] == list(full)  # same fields, same order
    differing = {n for n in full if wire[n].is_required() != full[n].is_required()}
    assert differing == {"agent_id", "mandate_id"}
