"""Per-Tenant Mandate templates (#382): caps, MCCs, validity and Agents, named once. A
Mandate made from one is the same complete, immutable Mandate a full request would make."""

from datetime import timedelta
from typing import Any

from tests.api.conftest import Api
from tests.api.test_decisions import Pay
from tests.api.test_mandates import Setup, _iso
from tests.api.test_tenants_payers_agents import assert_problem

EVIDENCE = {
    "method": "upi_mandate_ref",
    "reference": "UPI-MND-0001",
    "captured_at": "2026-11-02T09:25:00Z",
}


def template_body(setup: Setup, **overrides: Any) -> dict[str, Any]:
    return {
        "name": "groceries",
        "currency": "INR",
        "per_txn_cap": {"minor": 10_000_00, "currency": "INR"},
        "monthly_cap": {"minor": 50_000_00, "currency": "INR"},
        "allowed_mccs": ["5411", "5812"],
        "validity_days": 90,
        "allowed_agent_ids": setup.agent_ids,
    } | overrides


def make_template(setup: Setup, **overrides: Any) -> dict[str, Any]:
    response = setup.api.post(
        "/v1/mandate-templates", setup.tenant, template_body(setup, **overrides)
    )
    assert response.status_code == 201, response.text
    template: dict[str, Any] = response.json()
    return template


def from_template(setup: Setup, **overrides: Any):  # type: ignore[no-untyped-def]
    body = {
        "template": "groceries",
        "payer_id": setup.payer_id,
        "consent_evidence": EVIDENCE,
    } | overrides
    return setup.api.post("/v1/mandates", setup.tenant, body)


def test_a_template_is_created_read_and_listed(api: Api) -> None:
    setup = Setup(api)

    made = make_template(setup)
    read = api.client.get(f"/v1/mandate-templates/{made['template_id']}", headers=setup.tenant)
    listed = api.client.get("/v1/mandate-templates", headers=setup.tenant)

    assert made["template_id"].startswith("mtp_") and made["name"] == "groceries"
    assert read.json() == made
    assert listed.json()["data"] == [made]


def test_a_mandate_from_a_template_equals_the_one_the_full_terms_make(api: Api) -> None:
    setup = Setup(api)
    make_template(setup)

    made = from_template(setup)
    full = api.post(
        "/v1/mandates",
        setup.tenant,
        setup.body(valid_from=_iso(), expires_at=_iso(timedelta(days=90))),
    )

    assert made.status_code == 201, made.text
    expected = full.json()
    for field in ("allowed_agent_ids", "currency", "per_txn_cap", "monthly_cap", "allowed_mccs"):
        assert made.json()[field] == expected[field]
    assert made.json()["valid_from"] == expected["valid_from"]
    assert made.json()["expires_at"] == expected["expires_at"]
    assert made.json()["consent_evidence"] == EVIDENCE
    assert made.json()["template_id"] is not None
    assert expected["template_id"] is None
    stored = api.client.get(f"/v1/mandates/{made.json()['mandate_id']}", headers=setup.tenant)
    assert stored.json() == made.json()


def test_the_payer_can_be_named_by_its_external_ref(api: Api) -> None:
    setup = Setup(api)
    make_template(setup)
    payer = api.post(
        "/v1/payers",
        setup.tenant,
        {"display_name": "Ravi", "contact_ref": "tok_2", "external_ref": "cust-7"},
    ).json()

    made = from_template(setup, payer_id=None, payer_ref="cust-7")

    assert made.status_code == 201 and made.json()["payer_id"] == payer["payer_id"]
    assert_problem(from_template(setup, payer_ref="cust-7"), 422, "VALIDATION_FAILED")
    assert_problem(
        from_template(setup, payer_id=None, payer_ref="nobody"), 422, "VALIDATION_FAILED"
    )


def test_the_mandate_keeps_its_terms_when_the_template_is_replaced(api: Api) -> None:
    setup = Setup(api)
    make_template(setup)
    first = from_template(setup).json()
    replaced = api.post(
        "/v1/mandate-templates",
        setup.tenant,
        template_body(setup, per_txn_cap={"minor": 1_000_00, "currency": "INR"}),
    )

    assert_problem(replaced, 409, "TEMPLATE_EXISTS")  # a template is never edited in place
    make_template(setup, name="groceries-v2", per_txn_cap={"minor": 1_000_00, "currency": "INR"})
    second = from_template(setup, template="groceries-v2").json()

    assert second["per_txn_cap"]["minor"] == 1_000_00
    stored = api.client.get(f"/v1/mandates/{first['mandate_id']}", headers=setup.tenant).json()
    assert stored["per_txn_cap"]["minor"] == 10_000_00


def test_consent_evidence_is_never_defaulted(api: Api) -> None:
    setup = Setup(api)
    make_template(setup)
    body = {"template": "groceries", "payer_id": setup.payer_id}

    refused = api.post("/v1/mandates", setup.tenant, body)

    assert_problem(refused, 422, "VALIDATION_FAILED")
    assert "consent_evidence" in refused.text


def test_an_unknown_template_and_bad_overrides_name_the_problem(api: Api) -> None:
    setup = Setup(api)
    make_template(setup)

    usd = {"minor": 100_00, "currency": "USD"}
    make_template(setup, name="dollars", currency="USD", per_txn_cap=usd, monthly_cap=usd)

    unknown = from_template(setup, template="nope")
    wrong_rail = from_template(
        setup,
        template="dollars",
        rail_token={
            "rail": "razorpay",
            "customer_ref": "cust_1",
            "token_ref": "token_1",
            "display": "Visa 4242",
        },
    )

    assert_problem(unknown, 404, "TEMPLATE_NOT_FOUND")
    assert_problem(wrong_rail, 422, "VALIDATION_FAILED")
    assert "razorpay" in wrong_rail.text  # the problem names the rail that can't charge USD


def test_a_template_must_be_consistent_and_use_the_tenants_own_agents(api: Api) -> None:
    setup = Setup(api)
    stranger = Setup(api, "other-co")

    cap_over_month = template_body(
        setup,
        per_txn_cap={"minor": 90_000_00, "currency": "INR"},
    )
    refused = [
        api.post("/v1/mandate-templates", setup.tenant, cap_over_month),
        api.post(
            "/v1/mandate-templates",
            setup.tenant,
            template_body(setup, allowed_agent_ids=stranger.agent_ids),
        ),
        api.post("/v1/mandate-templates", setup.tenant, template_body(setup, validity_days=400)),
        api.post("/v1/mandate-templates", setup.tenant, template_body(setup, currency="XXX")),
    ]

    for response in refused:
        assert_problem(response, 422, "VALIDATION_FAILED")


def test_templates_are_managed_with_manage_and_stay_in_their_tenant(api: Api) -> None:
    setup = Setup(api)
    made = make_template(setup)
    decide_only = api.new_key(api.tenant_of(setup.tenant), {"decide"})
    other = Pay(api, "other-co")

    denied = api.post("/v1/mandate-templates", decide_only, template_body(setup, name="x"))
    hidden = api.client.get(f"/v1/mandate-templates/{made['template_id']}", headers=other.tenant)

    assert_problem(denied, 403, "INSUFFICIENT_SCOPE")
    assert_problem(hidden, 404, "TEMPLATE_NOT_FOUND")
    assert api.client.get("/v1/mandate-templates", headers=other.tenant).json()["data"] == []


def test_a_decision_under_a_templated_mandate_replays(api: Api) -> None:
    setup = Setup(api)
    make_template(setup)
    mandate = from_template(setup).json()

    decision = api.post(
        "/v1/decisions",
        setup.tenant,
        {
            "mandate_id": mandate["mandate_id"],
            "agent_id": setup.agent_ids[0],
            "amount": {"minor": 1_250_00, "currency": "INR"},
            "merchant": {"id": "m_1", "name": "FreshMart", "mcc": "5411"},
        },
    )

    assert decision.json()["outcome"] == "allow"
    api.assert_evidence_holds()
