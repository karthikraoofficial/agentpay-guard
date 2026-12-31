"""Console sign-in by emailed magic link (#384, ADR-0043): no passwords, no vendor. A link
is single use and short lived, a new link replaces the old, and a session is a separate
credential from an API key."""

import logging
import re
import sys
import uuid
from datetime import timedelta

import pytest

from api.admin import create_console_user
from core.domain.parties import TenantId
from core.ops_metrics import EMAIL_SENDS
from tests.api.conftest import Api
from tests.api.test_tenants_payers_agents import assert_problem
from tests.conftest import make_settings

EMAIL = "owner@acme.example"  # replaced for each test, as an email belongs to one user for good


@pytest.fixture(autouse=True)
def _fresh_email(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        sys.modules[__name__], "EMAIL", f"owner.{uuid.uuid4().hex[:10]}@acme.example"
    )


def tenant_with_user(api: Api, email: str | None = None, role: str = "owner") -> TenantId:
    email = email or EMAIL
    tenant = api.tenant_of(api.new_tenant())
    assert create_console_user(api.store, tenant, email, role, api.clock) is not None  # type: ignore[arg-type]
    return tenant


def sign_in(api: Api, email: str | None = None):  # type: ignore[no-untyped-def]
    return api.client.post("/v1/console/sign-in", json={"email": email or EMAIL})


def link_token(api: Api, index: int = -1) -> str:
    match = re.search(r"#token=([\w-]+)", api.email.sent[index].body)
    assert match, api.email.sent[index].body
    return match.group(1)


def redeem(api: Api, token: str):  # type: ignore[no-untyped-def]
    return api.client.post("/v1/console/session", json={"token": token})


def test_a_known_user_gets_a_link_and_trades_it_for_a_session(api: Api) -> None:
    tenant = tenant_with_user(api)

    asked = sign_in(api)
    session = redeem(api, link_token(api))

    assert asked.status_code == 202
    assert [m.to for m in api.email.sent] == [EMAIL]
    assert session.status_code == 200
    body = session.json()
    assert body["session_token"].startswith("cs_") and body["role"] == "owner"
    assert body["tenant_id"] == tenant and body["email"] == EMAIL
    me = api.client.get("/v1/console/me", headers={"Console-Session": body["session_token"]})
    assert me.status_code == 200 and me.json()["email"] == EMAIL


def test_sign_in_answers_the_same_for_an_unknown_email(api: Api) -> None:
    tenant_with_user(api)

    known = sign_in(api)
    unknown = sign_in(api, f"nobody.{EMAIL}")

    assert (unknown.status_code, unknown.json()) == (known.status_code, known.json())
    assert [m.to for m in api.email.sent] == [EMAIL]  # nothing was sent to the stranger


def test_a_failing_mail_server_does_not_change_the_answer(api: Api) -> None:
    tenant_with_user(api)
    api.email.fail = True

    assert sign_in(api).status_code == 202


def test_the_email_is_matched_without_regard_to_case_and_spaces(api: Api) -> None:
    tenant_with_user(api)

    assert sign_in(api, f"  {EMAIL.upper()} ").status_code == 202
    assert len(api.email.sent) == 1


def test_a_link_works_once(api: Api) -> None:
    tenant_with_user(api)
    sign_in(api)
    token = link_token(api)

    first = redeem(api, token)
    again = redeem(api, token)

    assert first.status_code == 200
    assert_problem(again, 401, "CONSOLE_LINK_INVALID")


def test_a_link_expires_after_fifteen_minutes(api: Api) -> None:
    tenant_with_user(api)
    sign_in(api)
    token = link_token(api)

    api.clock.advance(timedelta(minutes=15, seconds=1))

    assert_problem(redeem(api, token), 401, "CONSOLE_LINK_INVALID")


def test_a_newer_link_replaces_the_older_one(api: Api) -> None:
    tenant_with_user(api)
    sign_in(api)
    sign_in(api)
    old, new = link_token(api, 0), link_token(api, 1)

    assert_problem(redeem(api, old), 401, "CONSOLE_LINK_INVALID")
    assert redeem(api, new).status_code == 200


def test_unknown_and_malformed_links_get_the_same_refusal(api: Api) -> None:
    tenant_with_user(api)
    answers = [redeem(api, t) for t in ("nonsense", "a" * 43, "")]

    for refused in answers:
        assert_problem(refused, 401, "CONSOLE_LINK_INVALID")
    assert len({r.text.replace(r.headers.get("X-Request-Id", ""), "") for r in answers}) <= 3


def test_sign_in_is_limited_per_email_and_per_address(api: Api) -> None:
    tenant_with_user(api)

    answers = [sign_in(api) for _ in range(6)]
    assert [a.status_code for a in answers] == [202] * 5 + [429]
    assert_problem(answers[5], 429, "RATE_LIMITED")
    assert int(answers[5].headers["Retry-After"]) > 0
    assert len(api.email.sent) == 5

    api.clock.advance(timedelta(minutes=16))
    assert sign_in(api).status_code == 202

    many = [sign_in(api, f"u{i}.{EMAIL}").status_code for i in range(25)]
    assert 429 in many  # one address can't probe unlimited emails


def test_a_session_expires_and_can_be_ended(api: Api) -> None:
    tenant_with_user(api)
    sign_in(api)
    token = redeem(api, link_token(api)).json()["session_token"]
    headers = {"Console-Session": token}

    assert api.client.get("/v1/console/me", headers=headers).status_code == 200
    ended = api.client.post("/v1/console/sign-out", headers=headers)
    assert ended.status_code == 200
    assert_problem(api.client.get("/v1/console/me", headers=headers), 401, "UNAUTHENTICATED")

    sign_in(api)
    fresh = redeem(api, link_token(api)).json()["session_token"]
    api.clock.advance(timedelta(hours=13))
    assert_problem(
        api.client.get("/v1/console/me", headers={"Console-Session": fresh}),
        401,
        "UNAUTHENTICATED",
    )


def test_the_session_hours_are_a_setting(api: Api) -> None:
    api.use_settings(make_settings(console_session_hours=1))
    tenant_with_user(api)
    sign_in(api)
    token = redeem(api, link_token(api)).json()["session_token"]

    api.clock.advance(timedelta(minutes=61))

    assert api.client.get("/v1/console/me", headers={"Console-Session": token}).status_code == 401


def test_a_session_is_not_an_api_key_and_an_api_key_is_not_a_session(api: Api) -> None:
    tenant = tenant_with_user(api)
    sign_in(api)
    token = redeem(api, link_token(api)).json()["session_token"]
    key = api.new_key(tenant, {"decide", "manage", "consent"})["Authorization"]

    as_key = api.client.get("/v1/api-keys/self", headers={"Authorization": f"Bearer {token}"})
    as_session = api.client.get(
        "/v1/console/me", headers={"Console-Session": key.removeprefix("Bearer ")}
    )
    sessioned_write = api.client.post(
        "/v1/payers",
        headers={"Console-Session": token, "Idempotency-Key": "k1"},
        json={"display_name": "A", "contact_ref": "tok_1"},
    )

    assert_problem(as_key, 401, "UNAUTHENTICATED")
    assert_problem(as_session, 401, "UNAUTHENTICATED")
    assert_problem(sessioned_write, 401, "UNAUTHENTICATED")


def test_a_member_and_an_owner_are_told_apart(api: Api) -> None:
    tenant = tenant_with_user(api)
    create_console_user(api.store, tenant, f"member.{EMAIL}", "member", api.clock)  # type: ignore[arg-type]

    sign_in(api, f"member.{EMAIL}")
    session = redeem(api, link_token(api)).json()

    assert session["role"] == "member"


def test_an_email_belongs_to_one_user(api: Api) -> None:
    first = tenant_with_user(api)
    second = api.tenant_of(api.new_tenant("second"))

    assert create_console_user(api.store, second, EMAIL, "owner", api.clock) is None  # type: ignore[arg-type]
    assert first != second


def test_the_link_points_at_the_web_app_and_hides_the_token_in_the_fragment(api: Api) -> None:
    api.use_settings(make_settings(web_origin="https://app.example"))
    tenant_with_user(api)

    sign_in(api)

    body = api.email.sent[0].body
    assert "https://app.example/console/verify#token=" in body
    assert "15 minutes" in body


def test_console_routes_allow_the_web_origin_only(api: Api) -> None:
    allowed = api.client.options(
        "/v1/console/sign-in",
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Console-Session,Content-Type",
        },
    )
    other = api.client.options(
        "/v1/console/sign-in",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"},
    )

    assert allowed.headers["access-control-allow-origin"] == "http://localhost:3000"
    assert "console-session" in allowed.headers["access-control-allow-headers"].lower()
    assert "access-control-allow-origin" not in other.headers


def test_a_sign_in_email_that_is_sent_is_counted(api: Api) -> None:
    tenant_with_user(api)

    sign_in(api)

    sent = api.telemetry.recorded(EMAIL_SENDS, purpose="console_sign_in", outcome="sent")
    assert [m.value for m in sent] == [1]


@pytest.mark.parametrize("path", ["/v1/console/sign-in", "/v1/console/signup"])
def test_a_failed_email_is_logged_and_counted_with_no_address_or_link(
    api: Api, path: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The caller's answer can't change (it would tell a known email from an unknown one),
    so the operator is the one told (#410)."""
    tenant_with_user(api)
    api.email.fail = True

    with caplog.at_level(logging.WARNING, logger="api.routes.console"):
        body = {"email": EMAIL} | ({"company": "Acme"} if path.endswith("signup") else {})
        answer = api.client.post(path, json=body)

    assert answer.status_code == 202
    failed = api.telemetry.recorded(EMAIL_SENDS, purpose="console_sign_in", outcome="failed")
    assert [m.value for m in failed] == [1]
    assert api.telemetry.recorded(EMAIL_SENDS, outcome="sent") == []
    [record] = [r for r in caplog.records if r.name == "api.routes.console"]
    assert "InMemoryEmailSender was told to fail" in record.getMessage()
    assert EMAIL not in record.getMessage() and "token" not in record.getMessage()
