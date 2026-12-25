"""A Decision or Intent can name the Payer by the company's own ref instead of a Mandate id
(#376): the server picks the one active Mandate that fits, or says why it can't."""

from datetime import timedelta
from typing import Any

from tests.api.conftest import Api
from tests.api.test_decisions import Pay
from tests.api.test_intents import Intents, cart
from tests.api.test_mandates import _iso
from tests.api.test_tenants_payers_agents import assert_problem

REF = "cust-1001"


def with_ref(pay: Pay, ref: str = REF) -> str:
    """A second Payer carrying `ref`; returns its payer_id."""
    return pay.api.post(
        "/v1/payers",
        pay.tenant,
        {"display_name": "Ravi", "contact_ref": "tok_ref", "external_ref": ref},
    ).json()["payer_id"]


def grant(pay: Pay, payer_id: str, **overrides: Any) -> str:
    return pay.create(payer_id=payer_id, **overrides)["mandate_id"]


def ask_ref(pay: Pay, **overrides: Any):  # type: ignore[no-untyped-def]
    body = {
        "payer_ref": REF,
        "agent_id": pay.agent_ids[0],
        "amount": {"minor": 1_250_00, "currency": "INR"},
        "merchant": {"id": "m_1", "name": "FreshMart", "mcc": "5411"},
    } | overrides
    return pay.api.post("/v1/decisions", pay.tenant, body)


def test_the_payer_ref_picks_the_payers_only_active_mandate(api: Api) -> None:
    pay = Pay(api)
    mandate_id = grant(pay, with_ref(pay))

    answer = ask_ref(pay)

    assert answer.status_code == 200 and answer.json()["outcome"] == "allow"
    with api.store.transaction(pay.tenant_id()) as tx:
        decision = tx.get_decision(answer.json()["decision_id"])
    assert decision is not None and decision.mandate_id == mandate_id


def test_a_payer_ref_decision_matches_the_same_decision_by_mandate_id(api: Api) -> None:
    pay = Pay(api)
    mandate_id = grant(pay, with_ref(pay))

    by_ref = ask_ref(pay).json()
    by_id = ask_ref(pay, payer_ref=None, mandate_id=mandate_id).json()

    for field in ("outcome", "reason_codes", "risk_tier", "policy_pack"):
        assert by_ref[field] == by_id[field]
    api.assert_evidence_holds()


def test_exactly_one_of_mandate_id_and_payer_ref(api: Api) -> None:
    pay = Pay(api)
    mandate_id = grant(pay, with_ref(pay))

    both = ask_ref(pay, mandate_id=mandate_id)
    neither = ask_ref(pay, payer_ref=None)

    assert_problem(both, 422, "VALIDATION_FAILED")
    assert_problem(neither, 422, "VALIDATION_FAILED")


def test_an_unknown_ref_or_no_active_mandate_is_not_found(api: Api) -> None:
    pay = Pay(api)
    payer_id = with_ref(pay)

    no_mandate = ask_ref(pay)
    unknown = ask_ref(pay, payer_ref="nobody")
    grant(pay, payer_id)
    in_dollars = ask_ref(pay, amount={"minor": 100, "currency": "USD"})

    for refused in (no_mandate, unknown, in_dollars):
        assert_problem(refused, 404, "MANDATE_NOT_FOUND")


def test_only_active_mandates_are_candidates(api: Api) -> None:
    pay = Pay(api)
    payer_id = with_ref(pay)
    revoked = grant(pay, payer_id)
    api.post(f"/v1/mandates/{revoked}/revoke", pay.tenant, {"revoked_by": "payer"})
    grant(pay, payer_id, valid_from=_iso(timedelta(days=10)))  # not yet valid
    assert_problem(ask_ref(pay), 404, "MANDATE_NOT_FOUND")

    active = grant(pay, payer_id)

    assert ask_ref(pay).status_code == 200
    with api.store.transaction(pay.tenant_id()) as tx:
        assert tx.get_mandate(active) is not None

    api.clock.advance(timedelta(days=91))  # now expired
    assert_problem(ask_ref(pay), 404, "MANDATE_NOT_FOUND")


def test_a_mandate_that_does_not_list_the_agent_is_not_a_candidate(api: Api) -> None:
    pay = Pay(api)
    grant(pay, with_ref(pay), allowed_agent_ids=[pay.agent_ids[1]])

    assert_problem(ask_ref(pay), 404, "MANDATE_NOT_FOUND")
    assert ask_ref(pay, agent_id=pay.agent_ids[1]).status_code == 200


def test_two_fitting_mandates_are_ambiguous_and_listed(api: Api) -> None:
    pay = Pay(api)
    payer_id = with_ref(pay)
    first, second = grant(pay, payer_id), grant(pay, payer_id)

    refused = ask_ref(pay)

    assert_problem(refused, 409, "MANDATE_AMBIGUOUS")
    assert first in refused.json()["detail"] and second in refused.json()["detail"]
    with api.store.transaction(pay.tenant_id()) as tx:
        assert tx.read_audit_chain()[0] == []  # nothing was decided


def test_a_ref_never_reaches_another_tenants_payer(api: Api) -> None:
    pay, other = Pay(api), Pay(api, "other-co")
    grant(other, with_ref(other))

    assert_problem(ask_ref(pay), 404, "MANDATE_NOT_FOUND")


def test_a_bound_key_decides_by_payer_ref_alone(api: Api) -> None:
    from tests.api.test_agent_bound_keys import bound_headers

    pay = Pay(api)
    grant(pay, with_ref(pay))
    headers = bound_headers(pay, pay.agent_ids[0])
    body = {
        "payer_ref": REF,
        "amount": {"minor": 1_250_00, "currency": "INR"},
        "merchant": {"id": "m_1", "name": "FreshMart", "mcc": "5411"},
    }

    assert api.post("/v1/decisions", headers, body).json()["outcome"] == "allow"


def test_an_intent_check_resolves_the_mandate_the_same_way(api: Api) -> None:
    intents = Intents(api)
    mandate_id = grant(intents, with_ref(intents))
    body = {"payer_ref": REF, "agent_id": intents.agent_ids[0]} | cart()

    created = api.post("/v1/intents", intents.tenant, body)

    assert created.status_code == 201
    with api.store.transaction(intents.tenant_id()) as tx:
        check = tx.get_intent_check(created.json()["intent_id"])
    assert check is not None and check.mandate_id == mandate_id
    both = api.post("/v1/intents", intents.tenant, body | {"mandate_id": mandate_id})
    assert_problem(both, 422, "VALIDATION_FAILED")
