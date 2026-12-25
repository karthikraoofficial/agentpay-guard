"""Request dependencies: the Tenant, store, clock, telemetry, rail and idempotency key."""

from collections.abc import Callable
from typing import Annotated, Protocol

from fastapi import Depends, Header, Request

from api.errors import ApiError
from api.rate_window import RateWindow
from core.domain.console import ConsoleSessionGrant, hash_console_token
from core.domain.parties import AgentId, ApiKeyGrant, ApiKeyScope, hash_api_key
from core.policy.packs import LoadedPack
from core.ports import (
    CardCheckout,
    Clock,
    ConsoleDirectory,
    EmailSender,
    EventBus,
    IdempotencyKey,
    ModelCallCounter,
    ModelGateway,
    PaymentRail,
    SandboxDirectory,
    SecretBox,
    Telemetry,
    TenantDirectory,
    TenantId,
    UnitOfWork,
    WebhookSender,
    Workflow,
)
from core.rail_breaker import RailBreaker
from core.settings import Settings


class Store(
    UnitOfWork,
    TenantDirectory,
    ConsoleDirectory,
    SandboxDirectory,
    EventBus,
    ModelCallCounter,
    Protocol,
):
    """What the API needs from storage: tenant-scoped transactions, key lookup, the
    outbox the relay reads, and the Model spend cap's counts."""


def get_store(request: Request) -> Store:
    store: Store = request.app.state.store
    return store


def get_pack(request: Request) -> LoadedPack:
    pack: LoadedPack = request.app.state.policy_pack
    return pack


def get_clock(request: Request) -> Clock:
    clock: Clock = request.app.state.clock
    return clock


def get_telemetry(request: Request) -> Telemetry:
    telemetry: Telemetry = request.app.state.telemetry
    return telemetry


def get_gateway(request: Request) -> ModelGateway:
    gateway: ModelGateway = request.app.state.gateway
    return gateway


def get_rail(request: Request) -> PaymentRail:
    rail: PaymentRail = request.app.state.rail
    return rail


def get_card_checkout(request: Request) -> CardCheckout | None:
    checkout: CardCheckout | None = request.app.state.card_checkout
    return checkout


def get_rail_breaker(request: Request) -> RailBreaker:
    breaker: RailBreaker = request.app.state.rail_breaker
    return breaker


def get_secret_box(request: Request) -> SecretBox:
    box: SecretBox = request.app.state.secret_box
    return box


def get_workflow(request: Request) -> Workflow:
    workflow: Workflow = request.app.state.workflow
    return workflow


def get_app_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def authenticated_key(
    store: Annotated[Store, Depends(get_store)],
    authorization: Annotated[str | None, Header()] = None,
) -> ApiKeyGrant:
    """The key that signed the request. tenant_id never comes from a body."""
    grant = store.api_key(bearer_key_hash(authorization))
    if grant is None:
        raise ApiError(401, "UNAUTHENTICATED", "Send a valid API key as `Authorization: Bearer`.")
    return grant


def bearer_key_hash(authorization: str | None) -> str:
    """The hash of the Bearer key in an Authorization header; "" when there is none, which
    matches no stored key."""
    scheme, _, key = (authorization or "").partition(" ")
    return hash_api_key(key) if scheme == "Bearer" and key else ""


def authenticated_tenant(grant: Annotated[ApiKeyGrant, Depends(authenticated_key)]) -> TenantId:
    """The Tenant of a key with any scope: for reads, and revoking a Mandate."""
    return grant.tenant_id


def _scoped(scope: ApiKeyScope) -> Callable[[ApiKeyGrant], TenantId]:
    def tenant_with_scope(grant: Annotated[ApiKeyGrant, Depends(authenticated_key)]) -> TenantId:
        if scope not in grant.scopes:
            raise ApiError(
                403, "INSUFFICIENT_SCOPE", f"This API key doesn't have the `{scope}` scope."
            )
        return grant.tenant_id

    return tenant_with_scope


def require_idempotency_key(key: str | None) -> IdempotencyKey:
    """Every write needs an Idempotency-Key (non-negotiable 4)."""
    if not key or len(key) > 255:
        raise ApiError(
            400, "IDEMPOTENCY_KEY_MISSING", "Send an Idempotency-Key header (1-255 chars)."
        )
    return IdempotencyKey(key)


def idempotency_key(
    _tenant: Annotated[TenantId, Depends(authenticated_tenant)],
    key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> IdempotencyKey:
    """Checked after auth, so an unauthenticated write is a 401, not a 400."""
    return require_idempotency_key(key)


Tenant = Annotated[TenantId, Depends(authenticated_tenant)]


# Scoped Tenants (ADR-0011): Agent traffic, consent resolution, and Tenant-side writes.
def bound_agent(grant: Annotated[ApiKeyGrant, Depends(authenticated_key)]) -> AgentId | None:
    """The Agent the signing key is bound to, if any (#375)."""
    return grant.agent_id


BoundAgent = Annotated[AgentId | None, Depends(bound_agent)]


def agent_for_request(bound: AgentId | None, named: AgentId | None) -> AgentId:
    """Whose request this is: the key's own Agent, which a body may repeat but not change,
    or the one the body names when the key is bound to none."""
    if named is None:
        if bound is None:
            raise ApiError(
                422, "AGENT_ID_REQUIRED", "Name the Agent in `agent_id`, or use a key bound to one."
            )
        return bound
    if bound is not None and named != bound:
        raise ApiError(
            403, "AGENT_KEY_MISMATCH", "This API key is bound to another Agent than `agent_id`."
        )
    return named


DecideTenant = Annotated[TenantId, Depends(_scoped("decide"))]
ConsentTenant = Annotated[TenantId, Depends(_scoped("consent"))]
ManageTenant = Annotated[TenantId, Depends(_scoped("manage"))]
StoreDep = Annotated[Store, Depends(get_store)]
ClockDep = Annotated[Clock, Depends(get_clock)]
PackDep = Annotated[LoadedPack, Depends(get_pack)]
TelemetryDep = Annotated[Telemetry, Depends(get_telemetry)]
GatewayDep = Annotated[ModelGateway, Depends(get_gateway)]
SettingsDep = Annotated[Settings, Depends(get_app_settings)]
RailDep = Annotated[PaymentRail, Depends(get_rail)]
# None when the deployment doesn't reach Razorpay (#301).
CardCheckoutDep = Annotated[CardCheckout | None, Depends(get_card_checkout)]
BreakerDep = Annotated[RailBreaker, Depends(get_rail_breaker)]
WorkflowDep = Annotated[Workflow, Depends(get_workflow)]


def get_email_sender(request: Request) -> EmailSender:
    sender: EmailSender = request.app.state.email_sender
    return sender


def get_webhook_sender(request: Request) -> WebhookSender:
    sender: WebhookSender = request.app.state.webhook_sender
    return sender


def get_ping_limit(request: Request) -> RateWindow:
    limit: RateWindow = request.app.state.ping_limit
    return limit


SecretBoxDep = Annotated[SecretBox, Depends(get_secret_box)]
EmailSenderDep = Annotated[EmailSender, Depends(get_email_sender)]
WebhookSenderDep = Annotated[WebhookSender, Depends(get_webhook_sender)]
PingLimitDep = Annotated[RateWindow, Depends(get_ping_limit)]


def console_session(
    store: Annotated[Store, Depends(get_store)],
    clock: Annotated[Clock, Depends(get_clock)],
    console_session: Annotated[str | None, Header(alias="Console-Session")] = None,
) -> ConsoleSessionGrant:
    """The live Console session that signed the request (#384). It reads only the
    Console-Session header, so an API key sent there, or a session sent as a Bearer key,
    is refused: the two credentials never stand in for each other."""
    grant = (
        None
        if not console_session
        else store.console_session(hash_console_token(console_session), clock.now())
    )
    if grant is None:
        raise ApiError(401, "UNAUTHENTICATED", "Send a live session as `Console-Session`.")
    return grant


ConsoleSessionDep = Annotated[ConsoleSessionGrant, Depends(console_session)]
IdemKey = Annotated[IdempotencyKey, Depends(idempotency_key)]
