"""/v1/console: sign in to the Console by emailed one-time link (#384, ADR-0043).

POST /sign-in answers the same for every email, so it can't be used to find out who has an
account. POST /session trades a link for a session token, sent afterwards as the
`Console-Session` header (never as an API key). None of these take an Idempotency-Key: each is
a sign-in step, naturally safe to repeat, and a link works only once anyway.
"""

from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Header, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict

from api.deps import ClockDep, ConsoleSessionDep, EmailSenderDep, SettingsDep, StoreDep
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
from core.domain.parties import TenantId
from core.ports import EmailMessage, EmailNotSent, EmailSender
from core.settings import Settings

router = APIRouter(prefix="/v1/console", tags=["console"])

SIGN_INS_PER_EMAIL = 5
SIGN_INS_PER_ADDRESS = 20


class ConsoleLimits:
    """Sign-in requests allowed per email in 15 minutes and per address in an hour. Kept per
    API process, like the webhook ping limit: it slows guessing and mail bombing, and the
    links themselves are what protect an account."""

    def __init__(self) -> None:
        self.per_email = RateWindow(SIGN_INS_PER_EMAIL, LINK_TTL)
        self.per_address = RateWindow(SIGN_INS_PER_ADDRESS, timedelta(hours=1))


class SignInBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: Email


class SignInAccepted(BaseModel):
    status: str = "sent"
    detail: str = "If that email can sign in, a link is on its way. It works for 15 minutes."


class SessionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str


class SessionOut(BaseModel):
    session_token: str
    tenant_id: TenantId
    email: str
    role: ConsoleRole
    expires_at: AwareDatetime


class Me(BaseModel):
    tenant_id: TenantId
    email: str
    role: ConsoleRole
    expires_at: AwareDatetime


def _invalid_link() -> ApiError:
    # One answer for a link that was used, expired, replaced, malformed or never existed.
    return ApiError(401, "CONSOLE_LINK_INVALID", "This sign-in link is no longer valid.")


def _send_link(sender: EmailSender, settings: Settings, email: str, token: str) -> None:
    link = f"{settings.web_origin}/console/verify#token={token}"
    body = (
        "Use this link to sign in to the AgentPay Guard Console:\n\n"
        f"{link}\n\n"
        "It works once and for 15 minutes. If you didn't ask for it, ignore this email.\n"
    )
    try:
        sender.send(EmailMessage(to=email, subject="Your AgentPay Guard sign-in link", body=body))
    except EmailNotSent:
        pass  # the answer to the caller is the same either way


@router.post("/sign-in", status_code=202, response_model=SignInAccepted)
def sign_in(
    request: Request,
    body: SignInBody,
    background: BackgroundTasks,
    store: StoreDep,
    clock: ClockDep,
    sender: EmailSenderDep,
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
        background.add_task(_send_link, sender, settings, user.email, token)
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
    )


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
