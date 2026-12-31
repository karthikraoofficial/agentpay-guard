"""The Console API (#387): what a `manage` key can do, done with a Console session instead,
scoped to the session's Tenant. Only an owner mints or revokes keys, a key is shown once,
and the integration checklist is worked out from the records the Tenant already has."""

import sys
import uuid
from datetime import timedelta
from typing import Any

import pytest

from api.admin import create_console_user
from core.domain.parties import TenantId
from core.relay import relay_once
from tests.api.conftest import Api, RecordingSender, tenant_webhooks
from tests.api.test_signup import bearer, decide, link_token, signup
from tests.api.test_tenants_payers_agents import assert_problem

EMAIL = "owner@acme.example"  # replaced for each test: an email belongs to one user for good
EVERYTHING = 100_000  # the Postgres outbox is shared by every test in the run


@pytest.fixture(autouse=True)
def _fresh_email(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        sys.modules[__name__], "EMAIL", f"owner.{uuid.uuid4().hex[:10]}@acme.example"
    )


class Console:
    """A signed-up sandbox and a Console session for its owner."""

    def __init__(self, api: Api, email: str | None = None) -> None:
        self.api = api
        assert signup(api, email or EMAIL).status_code == 202
        session = api.client.post("/v1/console/session", json={"token": link_token(api)})
        assert session.status_code == 200, session.text
        body = session.json()
        self.tenant_id = TenantId(body["tenant_id"])
        api.tenants.append(self.tenant_id)
        self.keys: dict[str, Any] = body["sandbox_keys"]
        self.session = {"Console-Session": body["session_token"]}
        self._writes = 0

    def get(self, path: str, session: dict[str, str] | None = None) -> Any:
        return self.api.client.get(f"/v1/console{path}", headers=session or self.session)

    def post(
        self,
        path: str,
        body: dict[str, Any] | None = None,
        session: dict[str, str] | None = None,
        idem: str | None = None,
    ) -> Any:
        self._writes += 1
        headers = (session or self.session) | {"Idempotency-Key": idem or f"w-{self._writes}"}
        return self.api.client.post(f"/v1/console{path}", headers=headers, json=body)

    def member(self) -> dict[str, str]:
        """A session for a member of the same Tenant."""
        email = f"member.{EMAIL}"
        user = create_console_user(self.api.store, self.tenant_id, email, "member", self.api.clock)  # type: ignore[arg-type]
        assert user is not None
        self.api.client.post("/v1/console/sign-in", json={"email": email})
        session = self.api.client.post("/v1/console/session", json={"token": link_token(self.api)})
        assert session.json()["role"] == "member"
        return {"Console-Session": session.json()["session_token"]}


@pytest.fixture
def console(api: Api) -> Console:
    return Console(api)


# --- Keys ------------------------------------------------------------------------------


def test_an_owner_mints_an_agent_bound_key_shown_once(console: Console) -> None:
    agent_id = console.keys["agent_id"]

    made = console.post("/keys", {"scopes": ["decide"], "agent_id": agent_id}, idem="key-1")

    assert made.status_code == 201, made.text
    key = made.json()["api_key"]
    assert key.startswith("apg_test_")
    assert made.json()["agent_id"] == agent_id
    own = console.api.client.get("/v1/api-keys/self", headers=bearer(key)).json()
    assert own["tenant_id"] == console.tenant_id and own["scopes"] == ["decide"]
    again = console.post("/keys", {"scopes": ["decide"], "agent_id": agent_id}, idem="key-1")
    assert again.headers["Idempotent-Replayed"] == "true"
    assert again.json()["api_key"] is None
    assert again.json()["key_prefix"] == made.json()["key_prefix"]


def test_keys_are_listed_by_prefix_and_never_in_full(console: Console) -> None:
    made = console.post("/keys", {"scopes": ["consent", "manage"]}).json()

    listed = console.get("/keys")

    assert listed.status_code == 200
    rows = listed.json()["data"]
    assert made["key_prefix"] in [row["key_prefix"] for row in rows]
    assert len(rows) == 3  # the sandbox's two first keys, and this one
    for secret in (made["api_key"], console.keys["agent_key"], console.keys["tenant_key"]):
        assert secret not in listed.text
    assert all("api_key" not in row for row in rows)


def test_an_owner_revokes_a_key_and_it_stops_working_at_once(console: Console) -> None:
    key = console.keys["agent_key"]
    prefix = console.api.client.get("/v1/api-keys/self", headers=bearer(key)).json()["key_prefix"]

    revoked = console.post(f"/keys/{prefix}/revoke", idem="revoke-1")

    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["key_prefix"] == prefix
    assert_problem(decide(console.api, key), 401, "UNAUTHENTICATED")
    listed = {row["key_prefix"]: row for row in console.get("/keys").json()["data"]}
    assert listed[prefix]["revoked_at"] is not None
    assert console.post(f"/keys/{prefix}/revoke", idem="revoke-1").status_code == 200


def test_a_member_can_read_keys_but_not_mint_or_revoke_them(console: Console) -> None:
    member = console.member()
    prefix = console.get("/keys").json()["data"][0]["key_prefix"]

    assert console.get("/keys", member).status_code == 200
    assert_problem(console.post("/keys", {"scopes": ["decide"]}, member), 403, "CONSOLE_OWNER_ONLY")
    assert_problem(
        console.post(f"/keys/{prefix}/revoke", session=member), 403, "CONSOLE_OWNER_ONLY"
    )
    assert console.post("/agents", {"name": "Helper"}, member).status_code == 201


def test_a_key_for_another_tenants_agent_or_an_unknown_scope_is_refused(
    api: Api, console: Console
) -> None:
    other = Console(api, f"other.{EMAIL}")

    foreign = console.post("/keys", {"scopes": ["decide"], "agent_id": other.keys["agent_id"]})
    unknown = console.post("/keys", {"scopes": ["root"]})
    empty = console.post("/keys", {"scopes": []})

    assert_problem(foreign, 404, "AGENT_NOT_FOUND")
    assert unknown.status_code == 422 and empty.status_code == 422


def test_a_session_cannot_reach_another_tenants_keys(api: Api, console: Console) -> None:
    other = Console(api, f"other.{EMAIL}")
    theirs = other.get("/keys").json()["data"][0]["key_prefix"]

    assert theirs not in console.get("/keys").text
    assert_problem(console.post(f"/keys/{theirs}/revoke"), 404, "API_KEY_NOT_FOUND")
    assert other.get("/keys").json()["data"][0]["revoked_at"] is None


# --- Agents, the webhook endpoint and templates -----------------------------------------


def test_agents_are_listed_made_disabled_and_enabled(console: Console) -> None:
    made = console.post("/agents", {"name": "Checkout bot", "external_ref": "bot-1"})
    assert made.status_code == 201, made.text
    agent_id = made.json()["agent_id"]

    assert console.post(f"/agents/{agent_id}/disable").json()["status"] == "disabled"
    listed = {a["agent_id"]: a for a in console.get("/agents").json()["data"]}
    assert listed[agent_id]["status"] == "disabled"
    assert listed[console.keys["agent_id"]]["status"] == "active"
    assert console.post(f"/agents/{agent_id}/enable").json()["status"] == "active"
    assert_problem(console.post("/agents/agt_nope/disable"), 404, "AGENT_NOT_FOUND")


def test_the_webhook_endpoint_is_registered_rotated_and_pinged(console: Console) -> None:
    sender = RecordingSender()
    console.api.client.app.state.webhook_sender = sender  # type: ignore[attr-defined]
    url = f"https://hooks.example/{uuid.uuid4().hex}"

    made = console.post("/webhook-endpoint", {"url": url})
    assert made.status_code == 201, made.text
    assert made.json()["secret"].startswith("whsec_")
    assert console.get("/webhook-endpoint").json()["secret"] is None
    rotated = console.post("/webhook-endpoint/rotate-secret")
    assert rotated.json()["secret"] not in (None, made.json()["secret"])
    pinged = console.post("/webhook-endpoint/test")

    assert pinged.status_code == 200, pinged.text
    assert pinged.json()["delivered"] is True
    assert [u for u, _, _ in sender.sent] == [url]


def test_templates_are_made_and_listed(console: Console) -> None:
    made = console.post(
        "/mandate-templates",
        {
            "name": "groceries",
            "currency": "INR",
            "per_txn_cap": {"minor": 2_000_00, "currency": "INR"},
            "monthly_cap": {"minor": 8_000_00, "currency": "INR"},
            "allowed_mccs": ["5411"],
            "validity_days": 90,
            "allowed_agent_ids": [console.keys["agent_id"]],
        },
    )

    assert made.status_code == 201, made.text
    names = [t["name"] for t in console.get("/mandate-templates").json()["data"]]
    assert sorted(names) == ["groceries", "sandbox-default"]


# --- The integration checklist ----------------------------------------------------------


def test_the_checklist_fills_in_from_the_tenants_own_records(console: Console) -> None:
    api = console.api
    empty = console.get("/checklist")
    assert empty.status_code == 200, empty.text
    assert empty.json() == {
        "first_decision_at": None,
        "first_payment_at": None,
        "webhook_endpoint_registered_at": None,
        "first_webhook_delivered_at": None,
        "done": False,
    }

    sender = RecordingSender()
    console.post("/webhook-endpoint", {"url": f"https://hooks.example/{uuid.uuid4().hex}"})
    decision = decide(api, console.keys["agent_key"])
    paid = api.client.post(
        "/v1/payments",
        headers=bearer(console.keys["agent_key"]) | {"Idempotency-Key": "pay-1"},
        json={"decision_id": decision.json()["decision_id"]},
    )
    assert paid.status_code == 202, paid.text
    stepped = decide(api, console.keys["agent_key"], minor=6_000_00, idem="big-1")
    assert stepped.json()["outcome"] == "step_up"  # a consent_request.created event
    halfway = console.get("/checklist").json()
    relay_once(
        api.store,
        api.workflow,
        api.clock,
        tenant_webhooks(api.store, api.clock, sender),
        EVERYTHING,
    )
    done = console.get("/checklist").json()

    assert halfway["first_decision_at"] is not None
    assert halfway["first_payment_at"] is not None
    assert halfway["webhook_endpoint_registered_at"] is not None
    assert halfway["first_webhook_delivered_at"] is None and halfway["done"] is False
    assert done["first_webhook_delivered_at"] is not None and done["done"] is True


def test_an_event_given_up_on_or_sent_before_the_endpoint_does_not_count(
    console: Console,
) -> None:
    api = console.api
    decision = decide(api, console.keys["agent_key"])
    api.client.post(
        "/v1/payments",
        headers=bearer(console.keys["agent_key"]) | {"Idempotency-Key": "pay-1"},
        json={"decision_id": decision.json()["decision_id"]},
    )
    decide(api, console.keys["agent_key"], minor=6_000_00, idem="big-1")
    relay = tenant_webhooks(api.store, api.clock, RecordingSender())
    relay_once(api.store, api.workflow, api.clock, relay, EVERYTHING)  # no endpoint yet

    api.clock.advance(timedelta(seconds=1))
    console.post("/webhook-endpoint", {"url": f"https://hooks.example/{uuid.uuid4().hex}"})

    assert console.get("/checklist").json()["first_webhook_delivered_at"] is None


# --- Who can call it --------------------------------------------------------------------


def test_every_route_needs_a_session_and_every_write_an_idempotency_key(console: Console) -> None:
    client = console.api.client
    reads = ["/keys", "/agents", "/webhook-endpoint", "/mandate-templates", "/checklist"]
    writes = ["/keys", "/agents", "/webhook-endpoint", "/mandate-templates"]

    for path in reads:
        assert_problem(client.get(f"/v1/console{path}"), 401, "UNAUTHENTICATED")
        api_key = bearer(console.keys["tenant_key"])
        assert_problem(client.get(f"/v1/console{path}", headers=api_key), 401, "UNAUTHENTICATED")
    for path in writes:
        unkeyed = client.post(f"/v1/console{path}", headers=console.session, json={})
        assert_problem(unkeyed, 400, "IDEMPOTENCY_KEY_MISSING")


def test_a_disabled_tenant_is_refused(console: Console) -> None:
    console.api.store.disable_tenant(console.tenant_id, console.api.clock.now())

    assert_problem(console.get("/keys"), 403, "TENANT_DISABLED")
    assert_problem(console.post("/keys", {"scopes": ["decide"]}), 403, "TENANT_DISABLED")
