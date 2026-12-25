"""Self-serve signup and the sandbox it seeds (#386, ADR-0045): a company signs up with an
email, proves it by the emailed link, gets its keys once, and can make a guarded payment on
the mock rail with nothing else set up. Signup never tells anyone who has an account."""

import re
import sys
import uuid
from datetime import timedelta
from typing import Any

import pytest

from adapters.memory.rail import MockRail
from api.admin import disable_idle_sandboxes
from core.domain.parties import TenantId
from core.domain.rails import RailToken
from core.domain.sandbox import IDLE_DAYS, SANDBOX_PAYER_REF, SANDBOX_TEMPLATE
from tests.api.conftest import Api
from tests.api.test_rail_routing import BOTH
from tests.api.test_tenants_payers_agents import assert_problem
from tests.conftest import make_settings

EMAIL = "founder@acme.example"  # replaced for each test: an email belongs to one user for good
SHOP = {"id": "m_1", "name": "FreshMart", "mcc": "5411"}
REAL_TOKEN = RailToken(
    rail="razorpay",
    customer_ref="cust_1",
    token_ref="token_1",  # noqa: S106  (a made-up rail ref)
    display="visa •••• 4242",
)


@pytest.fixture(autouse=True)
def _fresh_email(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        sys.modules[__name__], "EMAIL", f"founder.{uuid.uuid4().hex[:10]}@acme.example"
    )


def signup(api: Api, email: str | None = None, company: str = "Acme") -> Any:
    return api.client.post("/v1/console/signup", json={"email": email or EMAIL, "company": company})


def link_token(api: Api, index: int = -1) -> str:
    match = re.search(r"#token=([\w-]+)", api.email.sent[index].body)
    assert match, api.email.sent[index].body
    return match.group(1)


def first_session(api: Api) -> dict[str, Any]:
    """Sign up, open the emailed link, and return the session (with the sandbox's keys)."""
    assert signup(api).status_code == 202
    session = api.client.post("/v1/console/session", json={"token": link_token(api)})
    assert session.status_code == 200, session.text
    body: dict[str, Any] = session.json()
    api.tenants.append(TenantId(body["tenant_id"]))  # so its chain is verified at the end
    return body


def bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def decide(api: Api, key: str, minor: int = 1_250_00, idem: str = "first-1") -> Any:
    return api.client.post(
        "/v1/decisions",
        headers=bearer(key) | {"Idempotency-Key": idem},
        json={
            "payer_ref": SANDBOX_PAYER_REF,
            "amount": {"minor": minor, "currency": "INR"},
            "merchant": SHOP,
        },
    )


def test_signup_then_the_first_session_shows_the_sandbox_keys_once(api: Api) -> None:
    body = first_session(api)

    keys = body["sandbox_keys"]
    assert keys["agent_key"].startswith("apg_test_") and keys["tenant_key"].startswith("apg_test_")
    assert keys["payer_ref"] == SANDBOX_PAYER_REF and keys["agent_id"].startswith("agt_")
    assert body["role"] == "owner" and body["email"] == EMAIL
    agent = api.client.get("/v1/api-keys/self", headers=bearer(keys["agent_key"])).json()
    tenant = api.client.get("/v1/api-keys/self", headers=bearer(keys["tenant_key"])).json()
    assert (agent["scopes"], agent["agent_id"]) == (["decide"], keys["agent_id"])
    assert sorted(tenant["scopes"]) == ["consent", "manage"] and tenant["agent_id"] is None
    # The next sign-in gets a session, but never the keys again.
    assert api.client.post("/v1/console/sign-in", json={"email": EMAIL}).status_code == 202
    again = api.client.post("/v1/console/session", json={"token": link_token(api)}).json()
    assert again["sandbox_keys"] is None
    assert again["tenant_id"] == body["tenant_id"]


def test_the_sandbox_pays_its_first_guarded_payment_with_nothing_else_set_up(api: Api) -> None:
    keys = first_session(api)["sandbox_keys"]

    decision = decide(api, keys["agent_key"])
    assert decision.status_code == 200, decision.text
    assert decision.json()["outcome"] == "allow"
    paid = api.client.post(
        "/v1/payments",
        headers=bearer(keys["agent_key"]) | {"Idempotency-Key": "pay-1"},
        json={"decision_id": decision.json()["decision_id"]},
    )

    assert paid.status_code == 202, paid.text
    assert paid.json()["rail"] == "mock"


def test_the_seed_is_a_payer_an_agent_a_template_and_a_mandate_from_it(api: Api) -> None:
    body = first_session(api)
    tenant = bearer(body["sandbox_keys"]["tenant_key"])

    payer = api.client.get(f"/v1/payers?external_ref={SANDBOX_PAYER_REF}", headers=tenant).json()
    templates = api.client.get("/v1/mandate-templates", headers=tenant).json()["data"]
    mandates = api.client.get(f"/v1/mandates?payer_id={payer['payer_id']}", headers=tenant).json()

    assert [t["name"] for t in templates] == [SANDBOX_TEMPLATE]
    (mandate,) = mandates["data"]
    assert mandate["template_id"] == templates[0]["template_id"]
    assert mandate["rail_token"]["rail"] == "mock"
    assert mandate["allowed_agent_ids"] == [body["sandbox_keys"]["agent_id"]]
    assert mandate["status"] == "active"


def test_signup_answers_the_same_for_an_email_that_already_has_a_tenant(api: Api) -> None:
    day = api.clock.now() - timedelta(days=1)
    before = api.store.sandboxes_created_since(day)

    first = signup(api)
    again = signup(api, company="Another name")

    assert (again.status_code, again.json()) == (first.status_code, first.json())
    assert api.store.sandboxes_created_since(day) == before + 1  # one Tenant, not two
    assert [m.to for m in api.email.sent] == [EMAIL, EMAIL]
    # The second email's link opens the same Tenant, with its keys, still never shown.
    session = api.client.post("/v1/console/session", json={"token": link_token(api)}).json()
    api.tenants.append(TenantId(session["tenant_id"]))
    assert session["sandbox_keys"] is not None


def test_signup_with_a_console_users_email_makes_no_tenant_and_leaks_nothing(api: Api) -> None:
    from api.admin import create_console_user

    existing = api.tenant_of(api.new_tenant())
    assert create_console_user(api.store, existing, EMAIL, "owner", api.clock) is not None
    stranger = f"new.{EMAIL}"

    known = signup(api)
    unknown = signup(api, stranger)

    assert (known.status_code, known.json()) == (unknown.status_code, unknown.json())
    session = api.client.post("/v1/console/session", json={"token": link_token(api, 0)}).json()
    assert session["tenant_id"] == existing and session["sandbox_keys"] is None
    api.tenants.append(
        TenantId(
            api.client.post("/v1/console/session", json={"token": link_token(api, 1)}).json()[
                "tenant_id"
            ]
        )
    )


def test_signups_from_one_address_are_limited(api: Api) -> None:
    api.use_settings(make_settings(signups_per_address_per_hour=2))
    for i in range(2):
        assert signup(api, f"{i}.{EMAIL}").status_code == 202

    refused = signup(api, f"3.{EMAIL}")

    assert_problem(refused, 429, "RATE_LIMITED")
    assert refused.headers["Retry-After"]
    api.clock.advance(timedelta(hours=1))
    assert signup(api, f"4.{EMAIL}").status_code == 202


def test_the_daily_cap_pauses_signups_for_everyone(api: Api) -> None:
    made_today = api.store.sandboxes_created_since(api.clock.now() - timedelta(days=1))
    api.use_settings(make_settings(signups_per_day=made_today + 1))
    assert signup(api).status_code == 202

    refused = signup(api, f"next.{EMAIL}")

    assert_problem(refused, 429, "SIGNUPS_PAUSED")
    assert [m.to for m in api.email.sent] == [EMAIL]


def test_signup_closed_at_zero_a_day(api: Api) -> None:
    api.use_settings(make_settings(signups_per_day=0))

    assert_problem(signup(api), 429, "SIGNUPS_PAUSED")
    assert api.email.sent == []


@pytest.mark.parametrize(
    "body",
    [{"email": "not-an-email", "company": "Acme"}, {"email": "a@b.example"}, {"company": "x"}],
    ids=["bad-email", "no-company", "no-email"],
)
def test_a_malformed_signup_is_422(api: Api, body: dict[str, str]) -> None:
    response = api.client.post("/v1/console/signup", json=body)

    assert_problem(response, 422, "VALIDATION_FAILED")


def test_a_sandbox_cant_name_a_real_rail_for_a_mandate(api: Api) -> None:
    body = first_session(api)
    tenant = bearer(body["sandbox_keys"]["tenant_key"])
    razorpay = REAL_TOKEN.model_dump()

    made = api.client.post(
        "/v1/mandates",
        headers=tenant | {"Idempotency-Key": "real-rail"},
        json={
            "template": SANDBOX_TEMPLATE,
            "payer_ref": SANDBOX_PAYER_REF,
            "rail_token": razorpay,
            "consent_evidence": {
                "method": "in_app_confirm",
                "reference": "x",
                "captured_at": api.clock.now().isoformat(),
            },
        },
    )

    assert_problem(made, 409, "SANDBOX_MOCK_RAIL_ONLY")


def test_a_sandbox_never_pays_on_a_real_rail_even_where_the_deployment_reaches_one(
    api: Api,
) -> None:
    body = first_session(api)
    tenant = TenantId(body["tenant_id"])
    real = MockRail()  # stands in for Razorpay: it counts every charge sent to it
    api.use_rails(
        make_settings(**BOTH),  # type: ignore[arg-type]
        {"mock": api.rail, "razorpay": real},  # type: ignore[dict-item]
    )
    # A Mandate on the real rail, as if one had slipped past the Mandate check.
    with api.store.transaction(tenant) as tx:
        payer = tx.find_payer_by_external_ref(SANDBOX_PAYER_REF)
        assert payer is not None
        (seeded,) = tx.list_mandates(payer.payer_id, 10, None)
        tx.add_mandate(
            seeded.model_copy(update={"mandate_id": "mnd_real_rail", "rail_token": REAL_TOKEN})
        )
    decision = api.client.post(
        "/v1/decisions",
        headers=bearer(body["sandbox_keys"]["agent_key"]) | {"Idempotency-Key": "real-1"},
        json={
            "mandate_id": "mnd_real_rail",
            "amount": {"minor": 1_250_00, "currency": "INR"},
            "merchant": SHOP,
        },
    ).json()

    paid = api.client.post(
        "/v1/payments",
        headers=bearer(body["sandbox_keys"]["agent_key"]) | {"Idempotency-Key": "pay-real"},
        json={"decision_id": decision["decision_id"]},
    )

    assert_problem(paid, 409, "MANDATE_NOT_PAYABLE")
    assert real.charges_made == 0


def test_an_idle_sandbox_is_disabled_and_every_key_stops_at_once(api: Api) -> None:
    keys = first_session(api)["sandbox_keys"]
    assert decide(api, keys["agent_key"]).status_code == 200
    api.clock.advance(timedelta(days=IDLE_DAYS + 1))
    lines: list[str] = []

    disabled = disable_idle_sandboxes(api.store, api.clock, lines.append)

    assert disabled >= 1 and any(body_line.startswith("disabled ") for body_line in lines)
    for key in (keys["agent_key"], keys["tenant_key"]):
        assert api.client.get("/v1/api-keys/self", headers=bearer(key)).status_code == 401
    assert_problem(decide(api, keys["agent_key"], idem="after"), 401, "UNAUTHENTICATED")
    # Disabled, never deleted: its chain still verifies when the test ends.


def test_a_sandbox_used_in_the_last_30_days_is_not_idle(api: Api) -> None:
    body = first_session(api)
    api.clock.advance(timedelta(days=IDLE_DAYS - 1))
    assert decide(api, body["sandbox_keys"]["agent_key"]).status_code == 200
    api.clock.advance(timedelta(days=2))

    idle = api.store.idle_sandboxes(api.clock.now() - timedelta(days=IDLE_DAYS))

    assert TenantId(body["tenant_id"]) not in idle


def test_a_new_sandbox_is_not_idle_before_30_days(api: Api) -> None:
    body = first_session(api)

    idle = api.store.idle_sandboxes(api.clock.now() - timedelta(days=IDLE_DAYS))

    assert TenantId(body["tenant_id"]) not in idle


def test_a_dry_run_disables_nothing(api: Api) -> None:
    keys = first_session(api)["sandbox_keys"]
    api.clock.advance(timedelta(days=IDLE_DAYS + 1))

    disable_idle_sandboxes(api.store, api.clock, lambda _: None, dry_run=True)

    assert api.client.get("/v1/api-keys/self", headers=bearer(keys["agent_key"])).status_code == 200
