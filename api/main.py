"""FastAPI entry point. OpenAPI docs are served at /docs."""

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from datetime import timedelta

from fastapi import FastAPI
from guard_mcp.remote import RemoteMcp
from pydantic import BaseModel
from sqlalchemy import create_engine
from starlette.middleware.cors import CORSMiddleware
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from adapters.email.smtp import email_sender as build_email_sender
from adapters.gateways import build_gateway
from adapters.otel.telemetry import OtelTelemetry
from adapters.postgres.store import PostgresStore
from adapters.rails import build_card_checkout, build_rails
from adapters.system_clock import SystemClock
from adapters.webhooks.secret_box import secret_box as build_secret_box
from adapters.webhooks.sender import HttpWebhookSender
from api import errors
from api.deps import Store
from api.rate_window import RateWindow
from api.routes import (
    api_keys,
    audit,
    card_registrations,
    consent_links,
    consent_requests,
    console,
    console_manage,
    decisions,
    demo_controls,
    disputes,
    intents,
    mandate_templates,
    mandates,
    parties,
    payments,
    rail_webhooks,
    review_links,
    webhook_endpoint,
)
from api.routes.console import ConsoleLimits
from api.routes.webhook_endpoint import PING_WINDOW, PINGS_PER_WINDOW
from core.demo_switches import SwitchedRail
from core.domain.parties import TenantId
from core.domain.rails import RailName
from core.model_spend import CappedGateway, daily_caps
from core.policy.packs import load_active_pack
from core.ports import (
    CardCheckout,
    Clock,
    EmailSender,
    ModelGateway,
    PaymentRail,
    SecretBox,
    Telemetry,
    WebhookSender,
    Workflow,
)
from core.rail_breaker import RailBreaker
from core.rail_routing import RoutedRail
from core.settings import Settings, get_settings
from workflows.client import TemporalWorkflow


class Health(BaseModel):
    status: str
    service: str
    version: str


def create_app(
    settings: Settings,
    *,
    store: Store | None = None,
    clock: Clock | None = None,
    telemetry: Telemetry | None = None,
    gateway: ModelGateway | None = None,
    workflow: Workflow | None = None,
    rail: PaymentRail | None = None,
    rails: Mapping[RailName, PaymentRail] | None = None,
    secret_box: SecretBox | None = None,
    email_sender: EmailSender | None = None,
    webhook_sender: WebhookSender | None = None,
    card_checkout: CardCheckout | None = None,
) -> FastAPI:
    """Build the app from explicit settings, so tests need no global state. Without a
    store, it uses Postgres at `settings.database_url` (connecting on first use).

    Raises PackError if the active Policy pack doesn't match its Manifest hash, so an
    edited pack can never decide silently.
    """
    otel = None if telemetry is not None else OtelTelemetry.from_settings(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        if otel is not None:
            otel.shutdown()

    app = FastAPI(title="AgentPay Guard", version=settings.app_version, lifespan=lifespan)
    app.state.policy_pack = load_active_pack(settings.policy_packs_dir, "default")
    app.state.store = store or PostgresStore(
        create_engine(str(settings.database_url), pool_pre_ping=True)
    )
    app.state.clock = clock or SystemClock()
    app.state.telemetry = telemetry or otel
    app.state.settings = settings
    # Every model call is counted against the Tenant's Model spend cap (ADR-0020).
    app.state.gateway = CappedGateway(
        gateway or build_gateway(settings, app.state.telemetry),
        app.state.store,
        app.state.clock,
        app.state.telemetry,
        daily_caps(settings),
    )
    # Only resolutions signal from here (best effort); the worker's relay starts workflows.
    app.state.workflow = workflow or TemporalWorkflow.from_settings(settings)
    app.state.secret_box = secret_box or build_secret_box(settings)
    app.state.email_sender = email_sender or build_email_sender(settings)
    # Only the webhook test ping sends from the API; real events go from the worker's relay.
    app.state.webhook_sender = webhook_sender or HttpWebhookSender()
    app.state.ping_limit = RateWindow(PINGS_PER_WINDOW, PING_WINDOW)
    app.state.console_limits = ConsoleLimits(settings.signups_per_address_per_hour)
    app.state.card_checkout = card_checkout or build_card_checkout(settings)
    reached: dict[RailName, PaymentRail] = dict(
        rails or ({settings.rail: rail} if rail else build_rails(settings, app.state.store))
    )
    if settings.demo_controls_tenant_id is not None and "mock" in reached:
        # Demo control switches (ADR-0032) act on the mock rail only (ADR-0033); every
        # other Tenant's calls pass straight through.
        reached["mock"] = SwitchedRail(
            reached["mock"],
            app.state.store,
            TenantId(settings.demo_controls_tenant_id),
            app.state.clock,
            timedelta(seconds=settings.demo_rail_outage_seconds),
        )
    # Each call goes to the rail its Payment is on (ADR-0033).
    app.state.rail = RoutedRail(reached, app.state.store)
    app.state.rail_breaker = RailBreaker(
        settings.rail_breaker_failures,
        timedelta(seconds=settings.rail_breaker_open_seconds),
        app.state.telemetry,
    )
    errors.install(app)
    app.include_router(api_keys.router)
    app.include_router(parties.router)
    app.include_router(mandates.router)
    app.include_router(mandate_templates.router)
    app.include_router(console.router)
    app.include_router(console_manage.router)
    app.include_router(decisions.router)
    app.include_router(intents.router)
    app.include_router(consent_requests.router)
    app.include_router(consent_links.router)
    app.include_router(payments.router)
    app.include_router(disputes.router)
    app.include_router(review_links.router)
    app.include_router(rail_webhooks.router)
    app.include_router(webhook_endpoint.router)
    app.include_router(audit.router)
    if settings.demo_controls_tenant_id is not None:
        # Demo controls exist only for the configured Demo Tenant on the mock rail (ADR-0032).
        app.include_router(demo_controls.router)
        # Real card mode (#301, ADR-0035): for the same Tenant, when Razorpay is reachable.
        app.include_router(card_registrations.router)
    # Remote MCP (#379, ADR-0044): each request calls this same app with its own key.
    app.router.routes.append(Route("/mcp", RemoteMcp(app), methods=["GET", "POST", "DELETE"]))
    app.add_middleware(_LinkCors, origin=settings.web_origin)

    @app.get("/healthz", tags=["ops"])
    def healthz() -> Health:
        """Liveness only: no Postgres or Temporal call, so a dependency blip never
        restarts the API."""
        return Health(status="ok", service=settings.app_name, version=settings.app_version)

    return app


class _LinkCors:
    """CORS for the consent screen and the dispute viewer, on the Consent link and Review
    link endpoints only and for the web origin only. Every other endpoint is for servers,
    so browsers get no CORS there."""

    PREFIXES = ("/v1/consent-link", "/v1/review-link", "/v1/console")

    def __init__(self, app: ASGIApp, origin: str) -> None:
        self._app = app
        self._cors = CORSMiddleware(
            app,
            allow_origins=[origin],
            allow_methods=["GET", "POST"],
            allow_headers=[
                "Consent-Link",
                "Review-Link",
                "Console-Session",
                "Idempotency-Key",
                "Content-Type",
            ],
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        linked = any(path == p or path.startswith(p + "/") for p in self.PREFIXES)
        if scope["type"] == "http" and linked:
            await self._cors(scope, receive, send)
        else:
            await self._app(scope, receive, send)


def asgi_app() -> FastAPI:
    """ASGI factory for uvicorn: `uvicorn api.main:asgi_app --factory`."""
    return create_app(get_settings())
