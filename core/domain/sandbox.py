"""Sandbox Tenants: what self-serve signup makes (#386, ADR-0045).

A signup makes a Tenant with test keys only, its owner, and a sandbox that already works:
a Payer with the External ref `sandbox-payer`, an Agent, a default Mandate template, and a
Mandate from it on the mock rail. The company's Agent can make a first guarded payment with
nothing else set up. A sandbox pays only on the mock rail, whatever else the deployment
reaches. After 30 idle days it is disabled (every key revoked), never deleted: its Audit
records are append-only.
"""

from datetime import datetime, timedelta

from pydantic import AwareDatetime, BaseModel, ConfigDict

from core.domain.console import ConsoleUser, ConsoleUserId, Email
from core.domain.mandate_templates import MandateTemplate
from core.domain.mandates import (
    ConsentEvidence,
    Mandate,
    MandateId,
    MandateTemplateId,
)
from core.domain.money import Money
from core.domain.parties import Agent, AgentId, Payer, PayerId, TenantId, new_id
from core.domain.rails import RailName, RailToken

SANDBOX_PAYER_REF = "sandbox-payer"
SANDBOX_AGENT_REF = "sandbox-agent"
SANDBOX_TEMPLATE = "sandbox-default"
SANDBOX_RAILS: frozenset[RailName] = frozenset({"mock"})
IDLE_DAYS = 30

# The mock rail's token that always captures (adapters/memory/rail.py, `token_that_captures`).
SANDBOX_RAIL_TOKEN = RailToken(
    rail="mock",
    customer_ref="cust_mock",
    token_ref="token_mock_captures",  # noqa: S106  (a mock rail ref, not a secret)
    display="visa •••• 1111",
)
# Groceries, restaurants, digital goods, software and general merchandise: enough for a
# first purchase without opening the sandbox to every merchant type.
SANDBOX_MCCS = ("5411", "5812", "5815", "5818", "5399")


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SandboxSeed(_Frozen):
    """Everything a signup writes, in one transaction or not at all."""

    tenant_id: TenantId
    company: str
    created_at: AwareDatetime
    owner: ConsoleUser
    payer: Payer
    agent: Agent
    template: MandateTemplate
    mandate: Mandate


class TenantProfile(_Frozen):
    """What a request needs to know about its Tenant beyond its id."""

    tenant_id: TenantId
    sandbox: bool
    disabled_at: AwareDatetime | None = None


def sandbox_seed(company: str, email: Email, now: datetime) -> SandboxSeed:
    """A new sandbox for `company`, owned by `email`. INR, because the mock rail and the
    default Policy pack's tiers are in INR."""
    tenant_id = TenantId(new_id("ten"))
    payer = Payer(
        payer_id=PayerId(new_id("pay")),
        tenant_id=tenant_id,
        display_name="Sandbox Payer",
        contact_ref="sandbox",
        created_at=now,
        external_ref=SANDBOX_PAYER_REF,
    )
    agent = Agent(
        agent_id=AgentId(new_id("agt")),
        tenant_id=tenant_id,
        name="Sandbox Agent",
        status="active",
        created_at=now,
        external_ref=SANDBOX_AGENT_REF,
    )
    template = MandateTemplate(
        template_id=MandateTemplateId(new_id("mtp")),
        tenant_id=tenant_id,
        name=SANDBOX_TEMPLATE,
        currency="INR",
        per_txn_cap=Money(minor=10_000_00, currency="INR"),
        monthly_cap=Money(minor=50_000_00, currency="INR"),
        allowed_mccs=SANDBOX_MCCS,
        validity_days=365,
        allowed_agent_ids=(agent.agent_id,),
        created_at=now,
    )
    terms = template.terms(
        payer_id=payer.payer_id,
        valid_from=now,
        # No real Payer agreed to anything: the sandbox's Payer is made up, and only the
        # mock rail can be charged for it.
        consent_evidence=ConsentEvidence(
            method="in_app_confirm", captured_at=now, reference="sandbox seed (#386)"
        ),
        rail_token=SANDBOX_RAIL_TOKEN,
        supersedes=None,
    )
    mandate = Mandate(
        mandate_id=MandateId(new_id("mnd")),
        tenant_id=tenant_id,
        created_at=now,
        template_id=template.template_id,
        **terms.model_dump(),
    )
    owner = ConsoleUser(
        user_id=ConsoleUserId(new_id("usr")),
        tenant_id=tenant_id,
        email=email,
        role="owner",
        created_at=now,
    )
    return SandboxSeed(
        tenant_id=tenant_id,
        company=company,
        created_at=now,
        owner=owner,
        payer=payer,
        agent=agent,
        template=template,
        mandate=mandate,
    )


def idle_since(now: datetime) -> datetime:
    """A sandbox with no Audit record since this moment is idle."""
    return now - timedelta(days=IDLE_DAYS)
