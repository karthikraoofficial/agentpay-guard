"""/v1/console: what a `manage` key can do, done with a Console session instead (#387).

Each route is a thin wrapper over the `/v1` route that does the same with a key, so the
Console has no capability a `manage` key lacks. The session names the Tenant: no body or
path ever does. Every write takes an `Idempotency-Key`. Only an owner mints or revokes keys;
a new key is shown once, in the response that makes it, and a replay of that response
shows only its prefix. A disabled Tenant (an idle sandbox, ADR-0045) is refused.
"""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from api.deps import (
    ClockDep,
    ConsoleSessionDep,
    PackDep,
    PingLimitDep,
    SecretBoxDep,
    StoreDep,
    WebhookSenderDep,
    require_idempotency_key,
)
from api.errors import ApiError
from api.idempotency import request_hash, run_idempotent
from api.routes import api_keys, mandate_templates, parties, webhook_endpoint
from api.routes.api_keys import ApiKeyRevoked
from api.routes.mandate_templates import TemplateCreate, TemplateOut, TemplatePage
from api.routes.parties import AgentCreate, AgentOut
from api.routes.webhook_endpoint import EndpointBody, EndpointOut, PingOut
from core.domain.console import ConsoleSessionGrant
from core.domain.live_terms import (
    LIVE_TERMS,
    LIVE_TERMS_VERSION,
    LiveTermsAcceptance,
    terms_hash,
)
from core.domain.parties import (
    AgentId,
    ApiKeyDetails,
    ApiKeyScope,
    api_key_prefix,
    hash_api_key,
    is_live_key,
    new_api_key,
)
from core.ports import IdempotencyKey

router = APIRouter(prefix="/v1/console", tags=["console"])


def console_user(session: ConsoleSessionDep, store: StoreDep) -> ConsoleSessionGrant:
    """The session, for a Tenant that isn't disabled."""
    profile = store.tenant_profile(session.tenant_id)
    if profile is None or profile.disabled_at is not None:
        raise ApiError(403, "TENANT_DISABLED", "This Tenant is disabled; its keys are revoked.")
    return session


ConsoleUser = Annotated[ConsoleSessionGrant, Depends(console_user)]


def console_owner(session: ConsoleUser) -> ConsoleSessionGrant:
    if session.role != "owner":
        raise ApiError(
            403, "CONSOLE_OWNER_ONLY", "Only an owner can mint or revoke keys or accept terms."
        )
    return session


ConsoleOwner = Annotated[ConsoleSessionGrant, Depends(console_owner)]


def console_idempotency_key(
    _session: ConsoleUser,
    key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> IdempotencyKey:
    """Checked after the session, so a write without one is a 401, not a 400."""
    return require_idempotency_key(key)


ConsoleIdemKey = Annotated[IdempotencyKey, Depends(console_idempotency_key)]


# --- API keys --------------------------------------------------------------------------


class KeyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scopes: Annotated[list[ApiKeyScope], Field(min_length=1)]
    # Bind the key to one of the Tenant's Agents (ADR-0011): its requests are that Agent's.
    agent_id: AgentId | None = None
    # An `apg_live_` key, once an owner has accepted the live terms (#388, ADR-0046).
    live: bool = False


class KeyMade(BaseModel):
    # Only in the response that made the key: copy it now, it is never shown again.
    api_key: str | None
    key_prefix: str
    scopes: list[ApiKeyScope]
    agent_id: AgentId | None
    live: bool
    created_at: AwareDatetime


class KeyOut(BaseModel):
    key_prefix: str
    scopes: list[ApiKeyScope]
    agent_id: AgentId | None
    live: bool
    created_at: AwareDatetime
    revoked_at: AwareDatetime | None


class KeyPage(BaseModel):
    data: list[KeyOut]


def _key_out(details: ApiKeyDetails) -> KeyOut:
    return KeyOut(
        key_prefix=details.key_prefix,
        scopes=sorted(details.scopes),
        agent_id=details.agent_id,
        live=is_live_key(details.key_prefix),
        created_at=details.created_at,
        revoked_at=details.revoked_at,
    )


def _without_key(model: BaseModel) -> BaseModel:
    return model.model_copy(update={"api_key": None})


@router.get("/keys", response_model=KeyPage)
def list_keys(session: ConsoleUser, store: StoreDep) -> KeyPage:
    """Every key the Tenant holds, revoked ones too, by prefix: never a key in full."""
    return KeyPage(data=[_key_out(d) for d in store.list_api_keys(session.tenant_id)])


@router.post("/keys", status_code=201, response_model=KeyMade)
def mint_key(
    request: Request,
    body: KeyCreate,
    session: ConsoleOwner,
    store: StoreDep,
    clock: ClockDep,
    key: ConsoleIdemKey,
) -> Response:
    """Mint a key with these scopes: a test key (`apg_test_`), or a live one (`apg_live_`)
    once an owner has accepted the current live terms. A live key decides but reaches no
    rail until one is connected for the Tenant (#388, ADR-0046)."""
    scopes = frozenset(body.scopes)
    if body.live and store.live_terms_acceptance(session.tenant_id, LIVE_TERMS_VERSION) is None:
        raise ApiError(
            403,
            "LIVE_TERMS_NOT_ACCEPTED",
            f"An owner must accept version {LIVE_TERMS_VERSION} of the live terms first.",
        )

    def write(now: datetime) -> tuple[int, KeyMade]:
        made = new_api_key(live=body.live)
        prefix = api_key_prefix(made)
        if not store.add_api_key(
            session.tenant_id, prefix, hash_api_key(made), scopes, now, body.agent_id
        ):
            raise ApiError(404, "AGENT_NOT_FOUND", f"No Agent {body.agent_id} in this Tenant.")
        return 201, KeyMade(
            api_key=made,
            key_prefix=prefix,
            scopes=sorted(scopes),
            agent_id=body.agent_id,
            live=body.live,
            created_at=now,
        )

    with store.transaction(session.tenant_id) as tx:
        return run_idempotent(
            tx, key, request_hash(request, body), clock, write, kept_as=_without_key
        )


@router.post("/keys/{key_prefix}/revoke", response_model=ApiKeyRevoked)
def revoke_key(
    request: Request,
    key_prefix: str,
    session: ConsoleOwner,
    store: StoreDep,
    clock: ClockDep,
    key: ConsoleIdemKey,
) -> Response:
    """Revoke one of the Tenant's keys by its prefix; it stops working at once."""

    def write(_now: datetime) -> tuple[int, ApiKeyRevoked]:
        return 200, api_keys.revoke_key(key_prefix, session.tenant_id, store, clock)

    with store.transaction(session.tenant_id) as tx:
        return run_idempotent(tx, key, request_hash(request, None), clock, write)


# --- The live terms --------------------------------------------------------------------


class TermsAccept(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str


class TermsAccepted(BaseModel):
    version: str
    terms_hash: str
    email: str
    accepted_at: AwareDatetime


class LiveTerms(BaseModel):
    version: str
    text: str
    terms_hash: str
    accepted: TermsAccepted | None


def _accepted(acceptance: LiveTermsAcceptance) -> TermsAccepted:
    return TermsAccepted.model_validate(
        acceptance.model_dump(include=set(TermsAccepted.model_fields))
    )


@router.get("/live-terms", response_model=LiveTerms)
def read_live_terms(session: ConsoleUser, store: StoreDep) -> LiveTerms:
    """The current live terms, and who in the Tenant accepted them and when, if anyone has."""
    acceptance = store.live_terms_acceptance(session.tenant_id, LIVE_TERMS_VERSION)
    return LiveTerms(
        version=LIVE_TERMS_VERSION,
        text=LIVE_TERMS[LIVE_TERMS_VERSION],
        terms_hash=terms_hash(LIVE_TERMS_VERSION),
        accepted=None if acceptance is None else _accepted(acceptance),
    )


@router.post("/live-terms/accept", response_model=TermsAccepted)
def accept_live_terms(
    request: Request,
    body: TermsAccept,
    session: ConsoleOwner,
    store: StoreDep,
    clock: ClockDep,
    key: ConsoleIdemKey,
) -> Response:
    """Accept the current live terms for the Tenant, as its owner. Name the version read,
    so terms that changed since are never accepted unseen. The first acceptance stands."""
    if body.version != LIVE_TERMS_VERSION:
        raise ApiError(
            409,
            "LIVE_TERMS_OUTDATED",
            f"The current live terms are version {LIVE_TERMS_VERSION}; read them again.",
        )

    def write(now: datetime) -> tuple[int, TermsAccepted]:
        stood = store.accept_live_terms(
            LiveTermsAcceptance(
                tenant_id=session.tenant_id,
                version=LIVE_TERMS_VERSION,
                terms_hash=terms_hash(LIVE_TERMS_VERSION),
                user_id=session.user_id,
                email=session.email,
                accepted_at=now,
            )
        )
        return 200, _accepted(stood)

    with store.transaction(session.tenant_id) as tx:
        return run_idempotent(tx, key, request_hash(request, body), clock, write)


# --- Agents ----------------------------------------------------------------------------


class AgentPage(BaseModel):
    data: list[AgentOut]


@router.get("/agents", response_model=AgentPage)
def list_agents(session: ConsoleUser, store: StoreDep) -> AgentPage:
    with store.transaction(session.tenant_id) as tx:
        agents = tx.list_agents()
    return AgentPage(
        data=[AgentOut.model_validate(a.model_dump(exclude={"tenant_id"})) for a in agents]
    )


@router.post("/agents", status_code=201, response_model=AgentOut)
def create_agent(
    request: Request,
    body: AgentCreate,
    session: ConsoleUser,
    store: StoreDep,
    clock: ClockDep,
    key: ConsoleIdemKey,
) -> Response:
    return parties.create_agent(request, body, session.tenant_id, store, clock, key)


@router.post("/agents/{agent_id}/disable", response_model=AgentOut)
def disable_agent(
    request: Request,
    agent_id: str,
    session: ConsoleUser,
    store: StoreDep,
    clock: ClockDep,
    key: ConsoleIdemKey,
) -> Response:
    return parties.disable_agent(request, agent_id, session.tenant_id, store, clock, key)


@router.post("/agents/{agent_id}/enable", response_model=AgentOut)
def enable_agent(
    request: Request,
    agent_id: str,
    session: ConsoleUser,
    store: StoreDep,
    clock: ClockDep,
    key: ConsoleIdemKey,
) -> Response:
    return parties.enable_agent(request, agent_id, session.tenant_id, store, clock, key)


# --- The webhook endpoint --------------------------------------------------------------


@router.get("/webhook-endpoint", response_model=EndpointOut)
def read_endpoint(session: ConsoleUser, store: StoreDep) -> EndpointOut:
    return webhook_endpoint.read_endpoint(session.tenant_id, store)


@router.post("/webhook-endpoint", response_model=EndpointOut)
def register_endpoint(
    request: Request,
    body: EndpointBody,
    session: ConsoleUser,
    store: StoreDep,
    clock: ClockDep,
    box: SecretBoxDep,
    key: ConsoleIdemKey,
) -> Response:
    return webhook_endpoint.register_endpoint(
        request, body, session.tenant_id, store, clock, box, key
    )


@router.post("/webhook-endpoint/rotate-secret", response_model=EndpointOut)
def rotate_secret(
    request: Request,
    session: ConsoleUser,
    store: StoreDep,
    clock: ClockDep,
    box: SecretBoxDep,
    key: ConsoleIdemKey,
) -> Response:
    return webhook_endpoint.rotate_secret(request, session.tenant_id, store, clock, box, key)


@router.post("/webhook-endpoint/test", response_model=PingOut)
def ping_endpoint(
    request: Request,
    session: ConsoleUser,
    store: StoreDep,
    clock: ClockDep,
    box: SecretBoxDep,
    sender: WebhookSenderDep,
    limit: PingLimitDep,
    key: ConsoleIdemKey,
) -> Response:
    return webhook_endpoint.ping_endpoint(
        request, session.tenant_id, store, clock, box, sender, limit, key
    )


# --- Mandate templates -----------------------------------------------------------------


@router.get("/mandate-templates", response_model=TemplatePage)
def list_templates(session: ConsoleUser, store: StoreDep) -> TemplatePage:
    return mandate_templates.list_templates(session.tenant_id, store)


@router.post("/mandate-templates", status_code=201, response_model=TemplateOut)
def create_template(
    request: Request,
    body: TemplateCreate,
    session: ConsoleUser,
    store: StoreDep,
    clock: ClockDep,
    pack: PackDep,
    key: ConsoleIdemKey,
) -> Response:
    return mandate_templates.create_template(
        request, body, session.tenant_id, store, clock, pack, key
    )


# --- The integration checklist ---------------------------------------------------------


class Checklist(BaseModel):
    first_decision_at: AwareDatetime | None
    first_payment_at: AwareDatetime | None
    webhook_endpoint_registered_at: AwareDatetime | None
    first_webhook_delivered_at: AwareDatetime | None
    done: bool


@router.get("/checklist", response_model=Checklist)
def checklist(session: ConsoleUser, store: StoreDep) -> Checklist:
    """How far the Tenant has got: its first Decision, its first Payment, its webhook
    endpoint, and the first event that endpoint took. Each is when the earliest record
    showing it was made, read from the records themselves; never a separate counter."""
    with store.transaction(session.tenant_id) as tx:
        progress = tx.integration_progress()
    return Checklist(**progress.model_dump(), done=progress.done)
