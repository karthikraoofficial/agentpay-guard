"""/v1/console: sign up (#386, ADR-0045) and sign in to the Console by emailed one-time link
(#384, ADR-0043).

POST /sign-in answers the same for every email, so it can't be used to find out who has an
account. POST /session trades a link for a session token, sent afterwards as the
`Console-Session` header (never as an API key). None of these take an Idempotency-Key: each is
a sign-in step, naturally safe to repeat, and a link works only once anyway.
"""

import logging
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Header, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, StringConstraints

from api.admin import AGENT_SCOPES, TENANT_SCOPES, create_key
from api.deps import (
    ClockDep,
    ConsoleSessionDep,
    EmailSenderDep,
    SettingsDep,
    Store,
    StoreDep,
    TelemetryDep,
)
from api.errors import ApiError
from api.rate_window import RateWindow
from core.domain.console import (
    LINK_TTL,
    ConsoleRole,
    ConsoleSession,
    Email,
    SignInLink,
    hash_console_token,
    new_session_token,
    new_sign_in_token,
)
from core.domain.parties import AgentId, TenantId
from core.domain.sandbox import SANDBOX_AGENT_REF, SANDBOX_PAYER_REF, sandbox_seed
from core.ops_metrics import EMAIL_SENDS
from core.ports import Clock, EmailMessage, EmailNotSent, EmailSender, Telemetry
from core.settings import Settings

router = APIRouter(prefix="/v1/console", tags=["console"])

log = logging.getLogger(__name__)

SIGN_IN_PURPOSE = "console_sign_in"  # the purpose of every email the API sends, so far
SIGN_INS_PER_EMAIL = 5
SIGN_INS_PER_ADDRESS = 20
SIGNUP_DAY = timedelta(days=1)


class ConsoleLimits:
    """Sign-in requests allowed per email in 15 minutes and per address in an hour, and
    signups per address in an hour. Kept per API process, like the webhook ping limit: it
    slows guessing and mail bombing, and the links themselves are what protect an account.
    The daily signup cap is counted in the store instead, across every process (#386)."""

    def __init__(self, signups_per_address_per_hour: int = 5) -> None:
        self.per_email = RateWindow(SIGN_INS_PER_EMAIL, LINK_TTL)
        self.per_address = RateWindow(SIGN_INS_PER_ADDRESS, timedelta(hours=1))
        self.signups_per_address = RateWindow(signups_per_address_per_hour, timedelta(hours=1))


class SignInBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: Email


class SignInAccepted(BaseModel):
    status: str = "sent"
    detail: str = "If that email can sign in, a link is on its way. It works for 15 minutes."


class SessionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str


class SignupBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: Email
    company: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class SignupAccepted(BaseModel):
    status: str = "sent"
    detail: str = (
        "Check your email: a sign-in link is on its way. It works once and for 15 minutes."
    )


class SandboxKeys(BaseModel):
    """A sandbox's first keys, shown once at its first sign-in and never again (#386)."""

    agent_key: str
    tenant_key: str
    agent_id: AgentId
    payer_ref: str = SANDBOX_PAYER_REF


class SessionOut(BaseModel):
    session_token: str
    tenant_id: TenantId
    email: str
    role: ConsoleRole
    expires_at: AwareDatetime
    sandbox_keys: SandboxKeys | None = None


class Me(BaseModel):
    tenant_id: TenantId
    email: str
    role: ConsoleRole
    expires_at: AwareDatetime


def _invalid_link() -> ApiError:
    # One answer for a link that was used, expired, replaced, malformed or never existed.
    return ApiError(401, "CONSOLE_LINK_INVALID", "This sign-in link is no longer valid.")


def _send_link(
    sender: EmailSender, telemetry: Telemetry, settings: Settings, email: str, token: str
) -> None:
    link = f"{settings.web_origin}/console/verify#token={token}"
    body = (
        "Use this link to sign in to the AgentPay Guard Console:\n\n"
        f"{link}\n\n"
        "It works once and for 15 minutes. If you didn't ask for it, ignore this email.\n"
    )
    try:
        sender.send(EmailMessage(to=email, subject="Your AgentPay Guard sign-in link", body=body))
    except EmailNotSent as exc:
        # The caller's answer is the same either way, so the operator is the one told (#410):
        # the adapter's reason only, never the address or the link.
        log.warning("Console sign-in email not sent: %s", exc)
        telemetry.count(EMAIL_SENDS, {"purpose": SIGN_IN_PURPOSE, "outcome": "failed"})
    else:
        telemetry.count(EMAIL_SENDS, {"purpose": SIGN_IN_PURPOSE, "outcome": "sent"})


@router.post("/sign-in", status_code=202, response_model=SignInAccepted)
def sign_in(
    request: Request,
    body: SignInBody,
    background: BackgroundTasks,
    store: StoreDep,
    clock: ClockDep,
    sender: EmailSenderDep,
    telemetry: TelemetryDep,
    settings: SettingsDep,
) -> SignInAccepted:
    now = clock.now()
    limits: ConsoleLimits = request.app.state.console_limits
    address = request.client.host if request.client else "unknown"
    wait = limits.per_email.take(body.email, now) or limits.per_address.take(address, now)
    if wait is not None:
        raise ApiError(
            429,
            "RATE_LIMITED",
            "Too many sign-in requests; try again shortly.",
            headers={"Retry-After": str(wait)},
        )
    user = store.console_user_by_email(body.email)
    if user is not None:
        token = new_sign_in_token()
        store.add_sign_in_link(
            SignInLink(
                token_hash=hash_console_token(token),
                tenant_id=user.tenant_id,
                user_id=user.user_id,
                created_at=now,
                expires_at=now + LINK_TTL,
            )
        )
        # After the response, so the time taken doesn't tell a known email from an unknown one.
        background.add_task(_send_link, sender, telemetry, settings, user.email, token)
    return SignInAccepted()


@router.post("/session", response_model=SessionOut)
def start_session(
    body: SessionBody, store: StoreDep, clock: ClockDep, settings: SettingsDep
) -> SessionOut:
    now = clock.now()
    user = store.redeem_sign_in_link(hash_console_token(body.token), now)
    if user is None:
        raise _invalid_link()
    token = new_session_token()
    expires_at = now + timedelta(hours=settings.console_session_hours)
    store.add_console_session(
        ConsoleSession(
            token_hash=hash_console_token(token),
            tenant_id=user.tenant_id,
            user_id=user.user_id,
            created_at=now,
            expires_at=expires_at,
        )
    )
    return SessionOut(
        session_token=token,
        tenant_id=user.tenant_id,
        email=user.email,
        role=user.role,
        expires_at=expires_at,
        sandbox_keys=_first_sandbox_keys(store, user.tenant_id, clock),
    )


def _first_sandbox_keys(store: Store, tenant_id: TenantId, clock: Clock) -> SandboxKeys | None:
    """Mint a sandbox's first keys at its first sign-in, once: a decide key bound to its
    Agent, and a consent and manage key for the company's back end. Test keys only."""
    if not store.claim_sandbox_keys(tenant_id, clock.now()):
        return None
    with store.transaction(tenant_id) as tx:
        agent = tx.find_agent_by_external_ref(SANDBOX_AGENT_REF)
    if agent is None:
        raise RuntimeError(f"Sandbox {tenant_id} has no {SANDBOX_AGENT_REF}")
    agent_key = create_key(
        store, tenant_id, AGENT_SCOPES, live=False, clock=clock, agent_id=agent.agent_id
    )
    tenant_key = create_key(store, tenant_id, TENANT_SCOPES, live=False, clock=clock)
    if agent_key is None or tenant_key is None:
        raise RuntimeError(f"Sandbox {tenant_id}'s keys couldn't be stored")
    return SandboxKeys(agent_key=agent_key, tenant_key=tenant_key, agent_id=agent.agent_id)


@router.post("/signup", status_code=202, response_model=SignupAccepted)
def signup(
    request: Request,
    body: SignupBody,
    background: BackgroundTasks,
    store: StoreDep,
    clock: ClockDep,
    sender: EmailSenderDep,
    telemetry: TelemetryDep,
    settings: SettingsDep,
) -> SignupAccepted:
    """Make a sandbox Tenant for a new email, or send a sign-in link to one that has one
    already. The answer is the same either way, so signup can't tell anyone who has an
    account (#386, ADR-0045)."""
    now = clock.now()
    limits: ConsoleLimits = request.app.state.console_limits
    address = request.client.host if request.client else "unknown"
    wait = limits.signups_per_address.take(address, now)
    if wait is not None:
        raise ApiError(
            429,
            "RATE_LIMITED",
            "Too many signups from here; try again later.",
            headers={"Retry-After": str(wait)},
        )
    if store.sandboxes_created_since(now - SIGNUP_DAY) >= settings.signups_per_day:
        raise ApiError(
            429,
            "SIGNUPS_PAUSED",
            "Signups are full for today; try again tomorrow.",
            headers={"Retry-After": str(int(SIGNUP_DAY.total_seconds()))},
        )
    user = store.console_user_by_email(body.email)
    if user is None:
        seed = sandbox_seed(body.company, body.email, now)
        # False if another signup for this email got there first: then that one's owner.
        user = seed.owner if store.create_sandbox(seed) else store.console_user_by_email(body.email)
    if user is not None:
        token = new_sign_in_token()
        store.add_sign_in_link(
            SignInLink(
                token_hash=hash_console_token(token),
                tenant_id=user.tenant_id,
                user_id=user.user_id,
                created_at=now,
                expires_at=now + LINK_TTL,
            )
        )
        background.add_task(_send_link, sender, telemetry, settings, user.email, token)
    return SignupAccepted()


@router.get("/me", response_model=Me)
def me(session: ConsoleSessionDep) -> Me:
    return Me(
        tenant_id=session.tenant_id,
        email=session.email,
        role=session.role,
        expires_at=session.expires_at,
    )


@router.post("/sign-out")
def sign_out(
    _session: ConsoleSessionDep,
    store: StoreDep,
    clock: ClockDep,
    console_session: Annotated[str, Header(alias="Console-Session")],
) -> dict[str, str]:
    store.end_console_session(hash_console_token(console_session), clock.now())
    return {"status": "signed_out"}
