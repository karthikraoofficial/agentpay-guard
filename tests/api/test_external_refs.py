"""A Payer or Agent can carry the company's own reference, unique per Tenant (#374), so an
integrator keeps no mapping table. Posting an existing ref returns the existing party."""

import pytest

from tests.api.conftest import Api

PAYER = {"display_name": "Asha", "contact_ref": "tok_9f2", "external_ref": "cust-1001"}
AGENT = {"name": "ShopBot", "external_ref": "bot-7"}


def test_a_payer_keeps_its_external_ref_and_can_be_found_by_it(api: Api) -> None:
    tenant = api.new_tenant()

    created = api.post("/v1/payers", tenant, PAYER)
    found = api.client.get("/v1/payers", params={"external_ref": "cust-1001"}, headers=tenant)

    assert created.status_code == 201
    assert created.json()["external_ref"] == "cust-1001"
    assert found.status_code == 200
    assert found.json() == created.json()
    assert api.client.get(f"/v1/payers/{created.json()['payer_id']}", headers=tenant).json() == (
        created.json()
    )


def test_a_payer_without_an_external_ref_reads_none(api: Api) -> None:
    tenant = api.new_tenant()

    created = api.post("/v1/payers", tenant, {"display_name": "Asha", "contact_ref": "tok_1"})

    assert created.status_code == 201
    assert created.json()["external_ref"] is None


def test_posting_a_known_payer_ref_returns_that_payer(api: Api) -> None:
    tenant = api.new_tenant()
    first = api.post("/v1/payers", tenant, PAYER).json()

    again = api.post("/v1/payers", tenant, PAYER)

    assert again.status_code == 200
    assert again.json() == first


def test_posting_a_known_payer_ref_with_other_details_is_refused(api: Api) -> None:
    tenant = api.new_tenant()
    api.post("/v1/payers", tenant, PAYER)

    renamed = api.post("/v1/payers", tenant, {**PAYER, "display_name": "Someone else"})
    retoken = api.post("/v1/payers", tenant, {**PAYER, "contact_ref": "tok_other"})

    for refused in (renamed, retoken):
        assert refused.status_code == 409
        assert refused.json()["code"] == "EXTERNAL_REF_CONFLICT"


def test_an_unknown_payer_ref_is_not_found(api: Api) -> None:
    tenant = api.new_tenant()

    response = api.client.get("/v1/payers", params={"external_ref": "nobody"}, headers=tenant)

    assert response.status_code == 404
    assert response.json()["code"] == "PAYER_NOT_FOUND"


def test_looking_up_a_payer_needs_a_ref(api: Api) -> None:
    response = api.client.get("/v1/payers", headers=api.new_tenant())

    assert response.status_code == 422


def test_two_tenants_may_use_the_same_ref_and_never_see_each_other(api: Api) -> None:
    ours, theirs = api.new_tenant("ours"), api.new_tenant("theirs")
    ours_payer = api.post("/v1/payers", ours, PAYER).json()

    missing = api.client.get("/v1/payers", params={"external_ref": "cust-1001"}, headers=theirs)
    theirs_payer = api.post("/v1/payers", theirs, {**PAYER, "display_name": "Ben"})

    assert missing.status_code == 404
    assert theirs_payer.status_code == 201
    assert theirs_payer.json()["payer_id"] != ours_payer["payer_id"]


@pytest.mark.parametrize("ref", ["", "   ", "x" * 201])
def test_a_bad_external_ref_is_a_validation_error(api: Api, ref: str) -> None:
    response = api.post("/v1/payers", api.new_tenant(), {**PAYER, "external_ref": ref})

    assert response.status_code == 422


def test_an_external_ref_is_trimmed(api: Api) -> None:
    tenant = api.new_tenant()
    api.post("/v1/payers", tenant, {**PAYER, "external_ref": "  cust-1001  "})

    found = api.client.get("/v1/payers", params={"external_ref": "cust-1001"}, headers=tenant)

    assert found.status_code == 200


def test_an_agent_keeps_its_external_ref_and_can_be_found_by_it(api: Api) -> None:
    tenant = api.new_tenant()

    created = api.post("/v1/agents", tenant, AGENT)
    found = api.client.get("/v1/agents", params={"external_ref": "bot-7"}, headers=tenant)

    assert created.status_code == 201
    assert created.json()["external_ref"] == "bot-7"
    assert found.status_code == 200
    assert found.json() == created.json()


def test_posting_a_known_agent_ref_returns_that_agent_with_its_current_status(api: Api) -> None:
    tenant = api.new_tenant()
    agent_id = api.post("/v1/agents", tenant, AGENT).json()["agent_id"]
    api.post(f"/v1/agents/{agent_id}/disable", tenant)

    again = api.post("/v1/agents", tenant, AGENT)

    assert again.status_code == 200
    assert (again.json()["agent_id"], again.json()["status"]) == (agent_id, "disabled")


def test_posting_a_known_agent_ref_with_another_name_is_refused(api: Api) -> None:
    tenant = api.new_tenant()
    api.post("/v1/agents", tenant, AGENT)

    refused = api.post("/v1/agents", tenant, {**AGENT, "name": "Other"})

    assert refused.status_code == 409
    assert refused.json()["code"] == "EXTERNAL_REF_CONFLICT"


def test_an_unknown_agent_ref_is_not_found_and_another_tenants_is_invisible(api: Api) -> None:
    ours, theirs = api.new_tenant("ours"), api.new_tenant("theirs")
    api.post("/v1/agents", ours, AGENT)

    response = api.client.get("/v1/agents", params={"external_ref": "bot-7"}, headers=theirs)

    assert response.status_code == 404
    assert response.json()["code"] == "AGENT_NOT_FOUND"


def test_a_payer_and_an_agent_may_share_a_ref(api: Api) -> None:
    tenant = api.new_tenant()

    payer = api.post("/v1/payers", tenant, {**PAYER, "external_ref": "same"})
    agent = api.post("/v1/agents", tenant, {**AGENT, "external_ref": "same"})

    assert (payer.status_code, agent.status_code) == (201, 201)
