"""Owner-minted live keys (#388, ADR-0046): an owner accepts the versioned live terms, and
only then can mint an `apg_live_` key. A live key decides, but every call that would reach
a rail answers `409 TENANT_RAIL_NOT_CONNECTED`, writes nothing and leaves the Decision free
to be paid, because this deployment reaches only the mock and Razorpay test rails."""

import hashlib
import sys
import uuid
from typing import Any

import pytest

from core.domain.live_terms import LIVE_TERMS, LIVE_TERMS_VERSION
from tests.api import test_console_api
from tests.api.conftest import Api
from tests.api.test_console_api import Console
from tests.api.test_signup import bearer, decide
from tests.api.test_tenants_payers_agents import assert_problem

# The text of every released version, pinned: a released version never changes, new terms
# are a new version (as with Policy packs, non-negotiable 6).
RELEASED = {"1": "3f2aede7cb6102078e29906502dbe5dd1e4a940449848921cf3a413a61590d28"}


EMAIL = "owner@acme.example"  # replaced for each test, as in test_console_api


@pytest.fixture(autouse=True)
def _fresh_email(monkeypatch: pytest.MonkeyPatch) -> None:
    # The Postgres store outlives a test, and an email belongs to one Console user for good:
    # each test signs up with its own, or it signs in to an earlier test's Tenant.
    email = f"owner.{uuid.uuid4().hex[:10]}@acme.example"
    monkeypatch.setattr(test_console_api, "EMAIL", email)
    monkeypatch.setattr(sys.modules[__name__], "EMAIL", email)


@pytest.fixture
def console(api: Api) -> Console:
    return Console(api)


def accept(console: Console, version: str = LIVE_TERMS_VERSION, **kw: Any) -> Any:
    return console.post("/live-terms/accept", {"version": version}, **kw)


def live_key(console: Console, scopes: list[str] | None = None) -> str:
    made = console.post(
        "/keys",
        {"scopes": scopes or ["decide"], "agent_id": console.keys["agent_id"], "live": True},
    )
    assert made.status_code == 201, made.text
    key: str = made.json()["api_key"]
    return key


def pay(api: Api, key: str, decision_id: str, idem: str = "pay-1") -> Any:
    return api.client.post(
        "/v1/payments",
        headers=bearer(key) | {"Idempotency-Key": idem},
        json={"decision_id": decision_id},
    )


def test_released_terms_never_change() -> None:
    for version, digest in RELEASED.items():
        assert hashlib.sha256(LIVE_TERMS[version].encode()).hexdigest() == digest, version
    assert LIVE_TERMS_VERSION in RELEASED


def test_the_terms_are_shown_with_their_version_and_who_accepted_them(console: Console) -> None:
    before = console.get("/live-terms").json()
    assert before["version"] == LIVE_TERMS_VERSION
    assert before["text"] == LIVE_TERMS[LIVE_TERMS_VERSION]
    assert before["accepted"] is None

    accepted = accept(console, idem="accept-1")
    after = console.get("/live-terms").json()

    assert accepted.status_code == 200, accepted.text
    assert after["accepted"]["email"] == EMAIL
    assert after["accepted"]["version"] == LIVE_TERMS_VERSION
    assert after["accepted"]["accepted_at"] is not None
    assert accept(console, idem="accept-1").headers["Idempotent-Replayed"] == "true"


def test_no_live_key_without_accepting_the_current_terms(console: Console) -> None:
    refused = console.post("/keys", {"scopes": ["decide"], "live": True})
    outdated = accept(console, version="0")

    assert_problem(refused, 403, "LIVE_TERMS_NOT_ACCEPTED")
    assert_problem(outdated, 409, "LIVE_TERMS_OUTDATED")
    assert console.get("/live-terms").json()["accepted"] is None


def test_only_an_owner_accepts_the_terms(console: Console) -> None:
    member = console.member()

    assert_problem(accept(console, session=member), 403, "CONSOLE_OWNER_ONLY")


def test_an_owner_mints_a_live_key_once_the_terms_are_accepted(console: Console) -> None:
    accept(console)

    key = live_key(console)

    assert key.startswith("apg_live_")
    listed = console.get("/keys").json()["data"]
    assert any(row["key_prefix"] == key[:16] and row["live"] for row in listed)
    assert not any(row["live"] for row in listed if row["key_prefix"] != key[:16])


def test_a_live_key_decides_but_a_payment_with_it_is_refused_and_frees_the_decision(
    console: Console,
) -> None:
    api = console.api
    accept(console)
    key = live_key(console)
    decision = decide(api, key)
    assert decision.status_code == 200, decision.text
    assert decision.json()["outcome"] == "allow"
    decision_id = decision.json()["decision_id"]

    refused = pay(api, key, decision_id)

    assert_problem(refused, 409, "TENANT_RAIL_NOT_CONNECTED")
    assert api.rail.charges_made == 0
    with api.store.transaction(console.tenant_id) as tx:
        assert tx.get_payment_for_decision(decision_id) is None  # type: ignore[arg-type]
    # Nothing was written, not even the Idempotency-Key: the same key and Decision still pay.
    paid = pay(api, console.keys["agent_key"], decision_id)
    assert paid.status_code == 202, paid.text


def test_a_live_key_never_reaches_a_rail_for_a_refund_or_a_upi_collect(console: Console) -> None:
    api = console.api
    accept(console)
    tenant_live = live_key(console, ["consent", "manage"])
    decision = decide(api, console.keys["agent_key"]).json()
    payment = pay(api, console.keys["agent_key"], decision["decision_id"]).json()
    payment_id = payment["payment_id"]

    refund = api.client.post(
        f"/v1/payments/{payment_id}/refunds",
        headers=bearer(tenant_live) | {"Idempotency-Key": f"r-{uuid.uuid4().hex}"},
        json={"amount": {"minor": 100, "currency": "INR"}, "reason": "test"},
    )
    collect = api.client.post(
        f"/v1/payments/{payment_id}/upi-collect",
        headers=bearer(tenant_live) | {"Idempotency-Key": "c-1"},
        json={"upi_address": "success@razorpay"},
    )

    assert_problem(refund, 409, "TENANT_RAIL_NOT_CONNECTED")
    assert_problem(collect, 409, "TENANT_RAIL_NOT_CONNECTED")


def test_an_unauthenticated_live_looking_key_is_still_a_401(api: Api) -> None:
    fake = "apg_live_" + "x" * 40

    assert_problem(pay(api, fake, "dec_nope"), 401, "UNAUTHENTICATED")
