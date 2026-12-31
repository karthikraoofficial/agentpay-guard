"""Console users, their sign-in links and sessions (#384, ADR-0043).

A person signs in to the Console with an emailed one-time link, never a password. Only the
hashes of a link's token and of a session's token are stored, as with Consent links. A
session is its own credential: it is not an API key and an API key is not a session.
"""

import hashlib
import secrets
from datetime import timedelta
from typing import Annotated, Literal, NewType

from pydantic import AwareDatetime, BaseModel, ConfigDict, StringConstraints

from core.domain.parties import TenantId

ConsoleUserId = NewType("ConsoleUserId", str)
ConsoleRole = Literal["owner", "member"]
Email = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        to_lower=True,
        max_length=254,
        pattern=r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$",
    ),
]

LINK_TTL = timedelta(minutes=15)
SESSION_TOKEN_PREFIX = "cs_"  # noqa: S105  # an API key starts apg_, so one is never taken for the other


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ConsoleUser(_Frozen):
    user_id: ConsoleUserId
    tenant_id: TenantId
    email: Email
    role: ConsoleRole
    created_at: AwareDatetime


class SignInLink(_Frozen):
    """One emailed link. Single use; a newer link for the same user revokes it."""

    token_hash: str
    tenant_id: TenantId
    user_id: ConsoleUserId
    created_at: AwareDatetime
    expires_at: AwareDatetime
    used_at: AwareDatetime | None = None
    revoked_at: AwareDatetime | None = None


class ConsoleSession(_Frozen):
    token_hash: str
    tenant_id: TenantId
    user_id: ConsoleUserId
    created_at: AwareDatetime
    expires_at: AwareDatetime
    ended_at: AwareDatetime | None = None


class ConsoleSessionGrant(_Frozen):
    """Who a live session speaks for."""

    tenant_id: TenantId
    user_id: ConsoleUserId
    email: Email
    role: ConsoleRole
    expires_at: AwareDatetime


def new_sign_in_token() -> str:
    return secrets.token_urlsafe(32)


def new_session_token() -> str:
    return SESSION_TOKEN_PREFIX + secrets.token_urlsafe(32)


def hash_console_token(token: str) -> str:
    return "sha256:" + hashlib.sha256(token.encode("utf-8")).hexdigest()


class IntegrationProgress(_Frozen):
    """How far a Tenant has wired AgentPay Guard in, for the Console's checklist (#387).
    Each step is the time of the earliest record that shows it, read from the records the
    Tenant already has, so there is no counter to drift: None until it has happened."""

    first_decision_at: AwareDatetime | None = None
    first_payment_at: AwareDatetime | None = None
    webhook_endpoint_registered_at: AwareDatetime | None = None
    # The first Tenant webhook event the endpoint took with a 2xx: delivered after the
    # endpoint was registered, and not given up on.
    first_webhook_delivered_at: AwareDatetime | None = None

    @property
    def done(self) -> bool:
        return None not in (
            self.first_decision_at,
            self.first_payment_at,
            self.webhook_endpoint_registered_at,
            self.first_webhook_delivered_at,
        )
