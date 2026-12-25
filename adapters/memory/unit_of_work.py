import threading
from collections.abc import Iterator
from collections.abc import Set as AbstractSet
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Literal

from core.decision_rate import KEEP_WINDOWS
from core.domain.audit import ZERO_HASH, SealedAuditRecord, StoredAuditRow
from core.domain.consent import (
    ConsentLink,
    ConsentRequest,
    ConsentRequestId,
    ConsentResolution,
    ConsentStatus,
)
from core.domain.console import (
    ConsoleSession,
    ConsoleSessionGrant,
    ConsoleUser,
    IntegrationProgress,
    SignInLink,
)
from core.domain.decisions import AuditRecordId, Decision, DecisionId
from core.domain.demo_controls import DemoControl, DemoControlKind
from core.domain.disputes import Dispute, DisputeId, ReviewLink
from core.domain.evidence import EvidencePack
from core.domain.idempotency import IdempotencyKey, IdempotencyRecord
from core.domain.intents import IntentCheck, IntentId
from core.domain.live_terms import LiveTermsAcceptance
from core.domain.mandate_templates import MandateTemplate
from core.domain.mandates import Mandate, MandateId, MandateTemplateId, RevokedBy
from core.domain.parties import (
    Agent,
    AgentId,
    AgentStatus,
    ApiKeyDetails,
    ApiKeyGrant,
    ApiKeyScope,
    Payer,
    PayerId,
)
from core.domain.payments import Payment, PaymentId, RailEvent
from core.domain.rails import RailName
from core.domain.refunds import Refund, RefundId
from core.domain.sandbox import SandboxSeed, TenantProfile
from core.domain.voids import Void
from core.domain.webhooks import TENANT_EVENT_TYPES, WebhookEndpoint
from core.ports import (
    ConsentBacklog,
    DecisionHistory,
    DomainEvent,
    EventBus,
    TenantDirectory,
    TenantId,
    UnitOfWork,
)


@dataclass
class _Sandbox:
    created_at: datetime
    keys_issued_at: datetime | None = None


@dataclass
class _TenantData:
    payers: dict[PayerId, Payer] = field(default_factory=dict)
    agents: dict[AgentId, Agent] = field(default_factory=dict)
    idempotency: dict[IdempotencyKey, IdempotencyRecord] = field(default_factory=dict)
    mandates: dict[MandateId, Mandate] = field(default_factory=dict)
    decisions: dict[DecisionId, Decision] = field(default_factory=dict)
    audit: dict[AuditRecordId, SealedAuditRecord] = field(default_factory=dict)
    head: tuple[int, str] = (0, ZERO_HASH)
    consents: dict[DecisionId, ConsentRequest] = field(default_factory=dict)
    intents: dict[IntentId, IntentCheck] = field(default_factory=dict)
    # event_id -> (event, done: delivered or given up, not before: when a retry is due)
    outbox: dict[str, tuple[DomainEvent, bool, datetime | None]] = field(default_factory=dict)
    links: dict[str, ConsentLink] = field(default_factory=dict)
    payments: dict[PaymentId, Payment] = field(default_factory=dict)
    voids: dict[DecisionId, Void] = field(default_factory=dict)
    rail_events: dict[str, RailEvent] = field(default_factory=dict)
    webhook: WebhookEndpoint | None = None
    disputes: dict[DisputeId, Dispute] = field(default_factory=dict)
    # dispute_id -> pack versions, oldest first
    packs: dict[DisputeId, tuple[EvidencePack, ...]] = field(default_factory=dict)
    review_links: dict[str, ReviewLink] = field(default_factory=dict)
    refunds: dict[RefundId, Refund] = field(default_factory=dict)
    demo_controls: list[DemoControl] = field(default_factory=list)
    decision_windows: dict[int, int] = field(default_factory=dict)
    templates: dict[MandateTemplateId, MandateTemplate] = field(default_factory=dict)
    # event_id -> when the relay delivered it (never set for one it gave up on)
    delivered: dict[str, datetime] = field(default_factory=dict)

    def copy(self) -> "_TenantData":
        return _TenantData(
            dict(self.payers),
            dict(self.agents),
            dict(self.idempotency),
            dict(self.mandates),
            dict(self.decisions),
            dict(self.audit),
            self.head,
            dict(self.consents),
            dict(self.intents),
            dict(self.outbox),
            dict(self.links),
            dict(self.payments),
            dict(self.voids),
            dict(self.rail_events),
            self.webhook,
            dict(self.disputes),
            dict(self.packs),
            dict(self.review_links),
            dict(self.refunds),
            list(self.demo_controls),
            dict(self.decision_windows),
            dict(self.templates),
            dict(self.delivered),
        )


class _Claims:
    """Idempotency keys held by open transactions, shared across threads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._held: set[tuple[TenantId, IdempotencyKey]] = set()

    def try_claim(self, claim: tuple[TenantId, IdempotencyKey]) -> bool:
        with self._lock:
            if claim in self._held:
                return False
            self._held.add(claim)
            return True

    def release(self, claims: set[tuple[TenantId, IdempotencyKey]]) -> None:
        with self._lock:
            self._held -= claims


class InMemoryTransaction:
    def __init__(self, tenant_id: TenantId, data: _TenantData, claims: _Claims) -> None:
        self._tenant_id = tenant_id
        self._data = data
        self._claims = claims
        self.held: set[tuple[TenantId, IdempotencyKey]] = set()

    @property
    def tenant_id(self) -> TenantId:
        return self._tenant_id

    def add_payer(self, payer: Payer) -> None:
        self._own(payer.tenant_id)
        self._data.payers[payer.payer_id] = payer

    def get_payer(self, payer_id: PayerId) -> Payer | None:
        return self._data.payers.get(payer_id)

    def find_payer_by_external_ref(self, external_ref: str) -> Payer | None:
        return next((p for p in self._data.payers.values() if p.external_ref == external_ref), None)

    def add_agent(self, agent: Agent) -> None:
        self._own(agent.tenant_id)
        self._data.agents[agent.agent_id] = agent

    def get_agent(self, agent_id: AgentId) -> Agent | None:
        return self._data.agents.get(agent_id)

    def find_agent_by_external_ref(self, external_ref: str) -> Agent | None:
        return next((a for a in self._data.agents.values() if a.external_ref == external_ref), None)

    def list_agents(self) -> list[Agent]:
        return sorted(self._data.agents.values(), key=lambda a: (a.created_at, a.agent_id))

    def integration_progress(self) -> IntegrationProgress:
        data = self._data
        endpoint = data.webhook
        delivered = [
            at
            for event_id, at in data.delivered.items()
            if endpoint is not None
            and at >= endpoint.created_at
            and data.outbox[event_id][0].event_type in TENANT_EVENT_TYPES
        ]
        return IntegrationProgress(
            first_decision_at=min((d.decided_at for d in data.decisions.values()), default=None),
            first_payment_at=min((p.created_at for p in data.payments.values()), default=None),
            webhook_endpoint_registered_at=endpoint.created_at if endpoint else None,
            first_webhook_delivered_at=min(delivered, default=None),
        )

    def set_agent_status(self, agent_id: AgentId, status: AgentStatus) -> Agent | None:
        agent = self._data.agents.get(agent_id)
        if agent is None:
            return None
        updated = agent.model_copy(update={"status": status})
        self._data.agents[agent_id] = updated
        return updated

    def add_mandate(self, mandate: Mandate) -> None:
        self._own(mandate.tenant_id)
        self._data.mandates[mandate.mandate_id] = mandate

    def get_mandate(self, mandate_id: MandateId) -> Mandate | None:
        return self._data.mandates.get(mandate_id)

    def revoke_mandate(self, mandate_id: MandateId, revoked_by: RevokedBy, at: datetime) -> bool:
        mandate = self._data.mandates.get(mandate_id)
        if mandate is None or mandate.revoked_at is not None:
            return False
        self._data.mandates[mandate_id] = mandate.model_copy(
            update={"revoked_by": revoked_by, "revoked_at": at}
        )
        return True

    def list_mandates(
        self, payer_id: PayerId, limit: int, before: tuple[datetime, MandateId] | None
    ) -> list[Mandate]:
        rows = sorted(
            (m for m in self._data.mandates.values() if m.payer_id == payer_id),
            key=lambda m: (m.created_at, m.mandate_id),
            reverse=True,
        )
        if before is not None:
            rows = [m for m in rows if (m.created_at, m.mandate_id) < before]
        return rows[:limit]

    def add_mandate_template(self, template: MandateTemplate) -> bool:
        self._own(template.tenant_id)
        if any(t.name == template.name for t in self._data.templates.values()):
            return False
        self._data.templates[template.template_id] = template
        return True

    def get_mandate_template(self, template_id: MandateTemplateId) -> MandateTemplate | None:
        return self._data.templates.get(template_id)

    def find_mandate_template(self, name: str) -> MandateTemplate | None:
        return next((t for t in self._data.templates.values() if t.name == name), None)

    def list_mandate_templates(self) -> list[MandateTemplate]:
        return sorted(self._data.templates.values(), key=lambda t: (t.created_at, t.template_id))

    def fitting_mandates(
        self, payer_ref: str, agent_id: AgentId, currency: str, now: datetime, limit: int
    ) -> list[Mandate]:
        payer = self.find_payer_by_external_ref(payer_ref)
        if payer is None:
            return []
        fitting = (
            m
            for m in self._data.mandates.values()
            if m.payer_id == payer.payer_id
            and m.currency == currency
            and agent_id in m.allowed_agent_ids
            and m.status(now) == "active"
        )
        return sorted(fitting, key=lambda m: (m.created_at, m.mandate_id))[:limit]

    def lock_mandate(self, mandate_id: MandateId) -> Mandate | None:
        return self._data.mandates.get(mandate_id)

    def add_decision(self, decision: Decision) -> None:
        self._own(decision.tenant_id)
        self._data.decisions[decision.decision_id] = decision

    def get_decision(self, decision_id: DecisionId) -> Decision | None:
        return self._data.decisions.get(decision_id)

    def list_related_decisions(
        self, mandate_id: MandateId, agent_id: AgentId, merchant_id: str
    ) -> list[Decision]:
        found = [
            d
            for d in self._data.decisions.values()
            if (d.mandate_id, d.agent_id, d.merchant_id) == (mandate_id, agent_id, merchant_id)
        ]
        return sorted(found, key=lambda d: (d.decided_at, d.decision_id))

    def list_payer_decisions(self, payer_id: PayerId, merchant_id: str) -> list[Decision]:
        mandates = {m for m, mandate in self._data.mandates.items() if mandate.payer_id == payer_id}
        found = [
            d
            for d in self._data.decisions.values()
            if d.mandate_id in mandates and d.merchant_id == merchant_id
        ]
        return sorted(found, key=lambda d: (d.decided_at, d.decision_id))

    def add_dispute(self, dispute: Dispute) -> None:
        self._own(dispute.tenant_id)
        if self.get_dispute_for_payment(dispute.payment_id) is not None:
            raise ValueError(f"Payment {dispute.payment_id} already has a Dispute")
        self._data.disputes[dispute.dispute_id] = dispute

    def get_dispute(self, dispute_id: DisputeId) -> Dispute | None:
        return self._data.disputes.get(dispute_id)

    def get_dispute_for_payment(self, payment_id: PaymentId) -> Dispute | None:
        return next((d for d in self._data.disputes.values() if d.payment_id == payment_id), None)

    def lock_dispute(self, dispute_id: DisputeId) -> Dispute | None:
        return self._data.disputes.get(dispute_id)

    def update_dispute(self, dispute: Dispute) -> None:
        self._own(dispute.tenant_id)
        if dispute.dispute_id not in self._data.disputes:
            raise ValueError(f"no Dispute {dispute.dispute_id}")
        self._data.disputes[dispute.dispute_id] = dispute

    def add_evidence_pack(self, pack: EvidencePack) -> None:
        versions = self._data.packs.get(pack.dispute_id, ())
        if pack.dispute_id not in self._data.disputes:
            raise ValueError(f"no Dispute {pack.dispute_id}")
        if any(v.version == pack.version for v in versions):
            raise ValueError(f"pack version {pack.version} of {pack.dispute_id} exists")
        self._data.packs[pack.dispute_id] = (*versions, pack)

    def add_review_link(self, link: ReviewLink) -> None:
        self._own(link.tenant_id)
        links = self._data.review_links
        for token_hash, old in list(links.items()):
            if old.dispute_id == link.dispute_id and old.revoked_at is None:
                links[token_hash] = old.model_copy(update={"revoked_at": link.created_at})
        links[link.token_hash] = link

    def get_review_link(self, token_hash: str) -> ReviewLink | None:
        return self._data.review_links.get(token_hash)

    def use_review_link(self, token_hash: str, at: datetime) -> None:
        link = self._data.review_links[token_hash]
        self._data.review_links[token_hash] = link.model_copy(update={"used_at": at})

    def evidence_pack_bodies(self, dispute_id: DisputeId) -> list[tuple[int, bytes]]:
        return [(v.version, v.body()) for v in self._data.packs.get(dispute_id, ())]

    def get_evidence_pack(self, dispute_id: DisputeId) -> EvidencePack | None:
        versions = self._data.packs.get(dispute_id, ())
        return max(versions, key=lambda v: v.version) if versions else None

    def audit_records_for(
        self, decision_ids: AbstractSet[DecisionId], up_to_seq: int
    ) -> list[SealedAuditRecord]:
        found = [
            s
            for s in self._data.audit.values()
            if s.record.decision_id in decision_ids and s.seq <= up_to_seq
        ]
        return sorted(found, key=lambda s: s.seq)

    def list_rail_events(self, payment_id: PaymentId) -> list[RailEvent]:
        found = [e for e in self._data.rail_events.values() if e.payment_id == payment_id]
        return sorted(found, key=lambda e: (e.received_at, e.event_id))

    def get_webhook_endpoint(self) -> WebhookEndpoint | None:
        return self._data.webhook

    def save_webhook_endpoint(self, endpoint: WebhookEndpoint) -> None:
        self._own(endpoint.tenant_id)
        self._data.webhook = endpoint

    def allowed_spend(self, mandate_id: MandateId, start: datetime, end: datetime) -> int:
        decisions, voided = self._data.decisions, self._data.voids
        # Processed Refunds come off the Decision they refund, in the month it counts.
        refunded: dict[DecisionId, int] = {}
        for r in self._data.refunds.values():
            if r.status == "processed":
                refunded[r.decision_id] = refunded.get(r.decision_id, 0) + r.amount.minor
        allowed = sum(
            d.amount.minor - refunded.get(d.decision_id, 0)
            for d in decisions.values()
            if d.mandate_id == mandate_id
            and d.outcome == "allow"
            and start <= d.decided_at < end
            and d.decision_id not in voided
        )
        approved = sum(
            decisions[c.decision_id].amount.minor - refunded.get(c.decision_id, 0)
            for c in self._data.consents.values()
            if c.resolution is not None
            and c.resolution.status == "approved"
            and c.decision_id not in voided
            and decisions[c.decision_id].mandate_id == mandate_id
            and start <= c.resolution.resolved_at < end
        )
        return allowed + approved

    def decision_history(
        self,
        mandate_id: MandateId,
        month: tuple[datetime, datetime],
        velocity: tuple[datetime, datetime] | None,
        merchant: tuple[PayerId, str] | None,
    ) -> DecisionHistory:
        mandates = self._data.mandates
        count = (
            None
            if velocity is None
            else sum(
                1
                for d in self._data.decisions.values()
                if d.mandate_id == mandate_id and velocity[0] < d.decided_at <= velocity[1]
            )
        )
        paid = (
            None
            if merchant is None
            else any(
                d.outcome == "allow"
                and d.merchant_id == merchant[1]
                and mandates[d.mandate_id].payer_id == merchant[0]
                and d.decision_id not in self._data.voids
                for d in self._data.decisions.values()
            )
        )
        return DecisionHistory(
            spent_minor=self.allowed_spend(mandate_id, *month),
            velocity_count=count,
            merchant_paid=paid,
        )

    def add_payment(self, payment: Payment) -> None:
        self._own(payment.tenant_id)
        if self.get_payment_for_decision(payment.decision_id) is not None:
            raise ValueError(f"Decision {payment.decision_id} already has a Payment")
        self._data.payments[payment.payment_id] = payment

    def get_payment(self, payment_id: PaymentId) -> Payment | None:
        return self._data.payments.get(payment_id)

    def get_payment_for_decision(self, decision_id: DecisionId) -> Payment | None:
        return next((p for p in self._data.payments.values() if p.decision_id == decision_id), None)

    def lock_payment(self, payment_id: PaymentId) -> Payment | None:
        return self._data.payments.get(payment_id)

    def add_rail_event(self, event: RailEvent) -> None:
        self._own(event.tenant_id)
        if event.event_id in self._data.rail_events:
            raise ValueError(f"rail event {event.event_id} is already kept")
        self._data.rail_events[event.event_id] = event

    def get_rail_event(self, event_id: str) -> RailEvent | None:
        return self._data.rail_events.get(event_id)

    def add_void(self, void: Void) -> None:
        self._own(void.tenant_id)
        if void.decision_id in self._data.voids:
            raise ValueError(f"Decision {void.decision_id} is already Voided")
        self._data.voids[void.decision_id] = void

    def get_void(self, decision_id: DecisionId) -> Void | None:
        return self._data.voids.get(decision_id)

    def add_demo_control(self, control: DemoControl) -> None:
        self._own(control.tenant_id)
        self._data.demo_controls.append(control)

    def get_demo_control(self, kind: DemoControlKind, target_id: str) -> DemoControl | None:
        found = [c for c in self._data.demo_controls if (c.kind, c.target_id) == (kind, target_id)]
        return min(found, key=lambda c: c.at) if found else None

    def latest_demo_control(self, kind: DemoControlKind, target_id: str) -> DemoControl | None:
        found = [c for c in self._data.demo_controls if (c.kind, c.target_id) == (kind, target_id)]
        return max(found, key=lambda c: (c.at, c.control_id)) if found else None

    def update_payment(self, payment: Payment) -> None:
        self._own(payment.tenant_id)
        if payment.payment_id not in self._data.payments:
            raise ValueError(f"no Payment {payment.payment_id}")
        self._data.payments[payment.payment_id] = payment

    def add_refund(self, refund: Refund) -> None:
        self._own(refund.tenant_id)
        if refund.refund_id in self._data.refunds:
            raise ValueError(f"Refund {refund.refund_id} already exists")
        self._data.refunds[refund.refund_id] = refund

    def lock_refund(self, refund_id: RefundId) -> Refund | None:
        return self._data.refunds.get(refund_id)

    def update_refund(self, refund: Refund) -> None:
        self._own(refund.tenant_id)
        if refund.refund_id not in self._data.refunds:
            raise ValueError(f"no Refund {refund.refund_id}")
        self._data.refunds[refund.refund_id] = refund

    def list_refunds(self, payment_id: PaymentId) -> list[Refund]:
        found = [r for r in self._data.refunds.values() if r.payment_id == payment_id]
        return sorted(found, key=lambda r: (r.created_at, r.refund_id))

    def add_intent_check(self, check: IntentCheck) -> None:
        self._own(check.tenant_id)
        self._data.intents[check.intent_id] = check

    def get_intent_check(self, intent_id: IntentId) -> IntentCheck | None:
        return self._data.intents.get(intent_id)

    def add_consent_request(self, consent: ConsentRequest) -> None:
        self._own(consent.tenant_id)
        self._data.consents[consent.decision_id] = consent

    def get_consent_request(self, decision_id: DecisionId) -> ConsentRequest | None:
        return self._data.consents.get(decision_id)

    def find_consent_request(self, consent_request_id: ConsentRequestId) -> ConsentRequest | None:
        return next(
            (c for c in self._data.consents.values() if c.consent_request_id == consent_request_id),
            None,
        )

    def list_consent_requests(
        self,
        status: ConsentStatus | None,
        now: datetime,
        limit: int,
        before: tuple[datetime, ConsentRequestId] | None,
    ) -> list[ConsentRequest]:
        rows = sorted(
            (c for c in self._data.consents.values() if status in (None, c.status(now))),
            key=lambda c: (c.created_at, c.consent_request_id),
            reverse=True,
        )
        if before is not None:
            rows = [c for c in rows if (c.created_at, c.consent_request_id) < before]
        return rows[:limit]

    def lock_consent_request(self, consent_request_id: ConsentRequestId) -> ConsentRequest | None:
        return self.find_consent_request(consent_request_id)

    def add_consent_link(self, link: ConsentLink) -> None:
        self._own(link.tenant_id)
        links = self._data.links
        for token_hash, old in list(links.items()):
            if old.consent_request_id == link.consent_request_id and old.revoked_at is None:
                links[token_hash] = old.model_copy(update={"revoked_at": link.created_at})
        links[link.token_hash] = link

    def get_consent_link(self, token_hash: str) -> ConsentLink | None:
        return self._data.links.get(token_hash)

    def publish(self, event: DomainEvent) -> None:
        self._own(event.tenant_id)
        self._data.outbox.setdefault(event.event_id, (event, False, None))

    def add_consent_resolution(self, resolution: ConsentResolution) -> None:
        self._own(resolution.tenant_id)
        consent = self._data.consents.get(resolution.decision_id)
        if consent is None or consent.consent_request_id != resolution.consent_request_id:
            raise ValueError(f"no Consent request {resolution.consent_request_id}")
        if consent.resolution is not None:
            raise ValueError(f"Consent request {resolution.consent_request_id} is resolved")
        self._data.consents[resolution.decision_id] = consent.model_copy(
            update={"resolution": resolution}
        )

    def count_decision_request(self, window: int) -> int:
        counts = self._data.decision_windows
        counts[window] = counts.get(window, 0) + 1
        if counts[window] == 1:
            for old in [w for w in counts if w < window - KEEP_WINDOWS]:
                del counts[old]
        return counts[window]

    def lock_chain_head(self) -> tuple[int, str]:
        return self._data.head

    def append_audit_record(self, sealed: SealedAuditRecord) -> None:
        self._own(sealed.record.tenant_id)
        if (sealed.seq - 1, sealed.prev_hash) != self._data.head:
            raise ValueError("Audit record does not follow the chain head")
        self._data.audit[sealed.record.audit_record_id] = sealed
        self._data.head = (sealed.seq, sealed.record_hash)

    def get_audit_record(self, audit_record_id: AuditRecordId) -> SealedAuditRecord | None:
        return self._data.audit.get(audit_record_id)

    def read_audit_chain(self) -> tuple[list[StoredAuditRow], tuple[int, str]]:
        rows = sorted(
            (StoredAuditRow.from_sealed(s) for s in self._data.audit.values()),
            key=lambda r: r.seq,
        )
        return rows, self._data.head

    def claim_idempotency_key(self, key: IdempotencyKey) -> bool:
        claim = (self._tenant_id, key)
        if claim in self.held:
            return True
        if not self._claims.try_claim(claim):
            return False
        self.held.add(claim)
        return True

    def get_idempotency_record(self, key: IdempotencyKey) -> IdempotencyRecord | None:
        return self._data.idempotency.get(key)

    def save_idempotency_record(self, record: IdempotencyRecord) -> None:
        self._data.idempotency[record.key] = record

    def _own(self, tenant_id: TenantId) -> None:
        if tenant_id != self._tenant_id:
            raise ValueError(f"record for {tenant_id} written in a transaction for another Tenant")


class InMemoryUnitOfWork:
    """The store held in process memory, for tests that don't need Postgres. A
    transaction works on a copy of its Tenant's data, kept only if the block succeeds."""

    def __init__(self) -> None:
        self._tenants: dict[TenantId, _TenantData] = {}
        self._keys: dict[str, ApiKeyGrant] = {}
        self._key_details: dict[str, ApiKeyDetails] = {}
        self._console_users: dict[str, ConsoleUser] = {}  # by email
        self._sign_in_links: dict[str, SignInLink] = {}
        self._console_sessions: dict[str, ConsoleSession] = {}
        self._sandboxes: dict[TenantId, _Sandbox] = {}
        self._disabled: dict[TenantId, datetime] = {}
        self._live_terms: dict[tuple[TenantId, str], LiveTermsAcceptance] = {}
        self._claims = _Claims()
        self._commit = threading.Lock()
        # (tenant_id, purpose, UTC day) -> model calls counted (ADR-0020). Kept outside
        # the Tenant data, so a count survives the rollback of the work around it.
        self._model_calls: dict[tuple[TenantId, str, date], int] = {}

    @contextmanager
    def transaction(self, tenant_id: TenantId) -> Iterator[InMemoryTransaction]:
        # Copy-on-transaction: concurrent transactions for one Tenant would overwrite
        # each other, so tests that need real concurrency use the Postgres store.
        working = self._tenants.get(tenant_id, _TenantData()).copy()
        tx = InMemoryTransaction(tenant_id, working, self._claims)
        try:
            yield tx
            with self._commit:
                self._tenants[tenant_id] = working
        finally:
            self._claims.release(tx.held)

    def create_tenant(self, tenant_id: TenantId, name: str, created_at: datetime) -> None:
        self._tenants.setdefault(tenant_id, _TenantData())

    def add_api_key(
        self,
        tenant_id: TenantId,
        key_prefix: str,
        key_hash: str,
        scopes: AbstractSet[ApiKeyScope],
        created_at: datetime,
        agent_id: AgentId | None = None,
    ) -> bool:
        data = self._tenants.get(tenant_id)
        if data is None or (agent_id is not None and agent_id not in data.agents):
            return False
        self._keys[key_hash] = ApiKeyGrant(
            tenant_id=tenant_id, scopes=frozenset(scopes), agent_id=agent_id
        )
        self._key_details[key_hash] = ApiKeyDetails(
            tenant_id=tenant_id,
            key_prefix=key_prefix,
            scopes=frozenset(scopes),
            created_at=created_at,
            agent_id=agent_id,
        )
        return True

    def api_key(self, key_hash: str) -> ApiKeyGrant | None:
        details = self._key_details.get(key_hash)
        if details is None or details.revoked_at is not None:
            return None
        return self._keys.get(key_hash)

    def api_key_details(self, tenant_id: TenantId, key_hash: str) -> ApiKeyDetails | None:
        details = self._key_details.get(key_hash)
        if details is None or details.tenant_id != tenant_id or details.revoked_at is not None:
            return None
        return details

    def list_api_keys(self, tenant_id: TenantId) -> list[ApiKeyDetails]:
        mine = [d for d in self._key_details.values() if d.tenant_id == tenant_id]
        return sorted(mine, key=lambda d: (d.created_at, d.key_prefix))

    def revoke_api_key(
        self, tenant_id: TenantId, key_prefix: str, at: datetime
    ) -> ApiKeyDetails | Literal["not_found", "ambiguous"]:
        named = [
            (h, d)
            for h, d in self._key_details.items()
            if d.tenant_id == tenant_id and d.key_prefix == key_prefix
        ]
        if not named:
            return "not_found"
        if len(named) > 1:
            return "ambiguous"
        key_hash, details = named[0]
        if details.revoked_at is None:
            details = details.model_copy(update={"revoked_at": at})
            self._key_details[key_hash] = details
        return details

    def add_console_user(self, user: ConsoleUser) -> bool:
        with self._commit:
            if user.tenant_id not in self._tenants or user.email in self._console_users:
                return False
            self._console_users[user.email] = user
            return True

    def console_user_by_email(self, email: str) -> ConsoleUser | None:
        return self._console_users.get(email)

    def _user(self, tenant_id: TenantId, user_id: str) -> ConsoleUser | None:
        return next(
            (
                u
                for u in self._console_users.values()
                if u.tenant_id == tenant_id and u.user_id == user_id
            ),
            None,
        )

    def add_sign_in_link(self, link: SignInLink) -> None:
        with self._commit:
            for old in list(self._sign_in_links.values()):
                if old.user_id == link.user_id and old.used_at is None and old.revoked_at is None:
                    self._sign_in_links[old.token_hash] = old.model_copy(
                        update={"revoked_at": link.created_at}
                    )
            self._sign_in_links[link.token_hash] = link

    def redeem_sign_in_link(self, token_hash: str, now: datetime) -> ConsoleUser | None:
        with self._commit:
            link = self._sign_in_links.get(token_hash)
            if link is None or link.used_at or link.revoked_at or now >= link.expires_at:
                return None
            self._sign_in_links[token_hash] = link.model_copy(update={"used_at": now})
            return self._user(link.tenant_id, link.user_id)

    def add_console_session(self, session: ConsoleSession) -> None:
        with self._commit:
            self._console_sessions[session.token_hash] = session

    def console_session(self, token_hash: str, now: datetime) -> ConsoleSessionGrant | None:
        session = self._console_sessions.get(token_hash)
        if session is None or session.ended_at or now >= session.expires_at:
            return None
        user = self._user(session.tenant_id, session.user_id)
        if user is None:
            return None
        return ConsoleSessionGrant(
            tenant_id=user.tenant_id,
            user_id=user.user_id,
            email=user.email,
            role=user.role,
            expires_at=session.expires_at,
        )

    def end_console_session(self, token_hash: str, now: datetime) -> bool:
        with self._commit:
            session = self._console_sessions.get(token_hash)
            if session is None or session.ended_at:
                return False
            self._console_sessions[token_hash] = session.model_copy(update={"ended_at": now})
            return True

    def accept_live_terms(self, acceptance: LiveTermsAcceptance) -> LiveTermsAcceptance:
        with self._commit:
            return self._live_terms.setdefault(
                (acceptance.tenant_id, acceptance.version), acceptance
            )

    def live_terms_acceptance(
        self, tenant_id: TenantId, version: str
    ) -> LiveTermsAcceptance | None:
        return self._live_terms.get((tenant_id, version))

    def create_sandbox(self, seed: SandboxSeed) -> bool:
        with self._commit:
            if seed.owner.email in self._console_users or seed.tenant_id in self._tenants:
                return False
            data = _TenantData()
            data.payers[seed.payer.payer_id] = seed.payer
            data.agents[seed.agent.agent_id] = seed.agent
            data.templates[seed.template.template_id] = seed.template
            data.mandates[seed.mandate.mandate_id] = seed.mandate
            self._tenants[seed.tenant_id] = data
            self._console_users[seed.owner.email] = seed.owner
            self._sandboxes[seed.tenant_id] = _Sandbox(created_at=seed.created_at)
            return True

    def sandboxes_created_since(self, since: datetime) -> int:
        return sum(1 for s in self._sandboxes.values() if s.created_at >= since)

    def tenant_profile(self, tenant_id: TenantId) -> TenantProfile | None:
        if tenant_id not in self._tenants:
            return None
        sandbox = self._sandboxes.get(tenant_id)
        return TenantProfile(
            tenant_id=tenant_id,
            sandbox=sandbox is not None,
            disabled_at=self._disabled.get(tenant_id),
        )

    def claim_sandbox_keys(self, tenant_id: TenantId, at: datetime) -> bool:
        with self._commit:
            sandbox = self._sandboxes.get(tenant_id)
            if sandbox is None or sandbox.keys_issued_at or tenant_id in self._disabled:
                return False
            sandbox.keys_issued_at = at
            return True

    def idle_sandboxes(self, since: datetime) -> list[TenantId]:
        idle = [
            (s.created_at, tenant_id)
            for tenant_id, s in self._sandboxes.items()
            if tenant_id not in self._disabled
            and s.created_at < since
            and not any(d.decided_at >= since for d in self._tenants[tenant_id].decisions.values())
        ]
        return [tenant_id for _, tenant_id in sorted(idle)]

    def disable_tenant(self, tenant_id: TenantId, at: datetime) -> int:
        with self._commit:
            self._disabled.setdefault(tenant_id, at)
            revoked = 0
            for key_hash, details in list(self._key_details.items()):
                if details.tenant_id == tenant_id and details.revoked_at is None:
                    self._key_details[key_hash] = details.model_copy(update={"revoked_at": at})
                    revoked += 1
            return revoked

    def consent_link(self, token_hash: str) -> ConsentLink | None:
        for data in list(self._tenants.values()):
            if token_hash in data.links:
                return data.links[token_hash]
        return None

    def review_link(self, token_hash: str) -> ReviewLink | None:
        for data in list(self._tenants.values()):
            if token_hash in data.review_links:
                return data.review_links[token_hash]
        return None

    def take_model_call(self, tenant_id: TenantId, purpose: str, day: date, limit: int) -> bool:
        with self._commit:
            key = (tenant_id, purpose, day)
            if self._model_calls.get(key, 0) >= limit:
                return False
            self._model_calls[key] = self._model_calls.get(key, 0) + 1
            return True

    def scheduled_payments(
        self, created_before: datetime, now: datetime, rail: RailName | None = None
    ) -> list[tuple[TenantId, PaymentId]]:
        due = [
            (p.created_at, tenant_id, p.payment_id)
            for tenant_id, data in list(self._tenants.items())
            for p in data.payments.values()
            if p.status == "scheduled"
            and p.rail_asked_at < created_before
            and (p.debit_after is None or p.debit_after <= now)
            and not p.awaits_payer
            and rail in (None, p.rail)
        ]
        return [(tenant_id, payment_id) for _, tenant_id, payment_id in sorted(due)]

    def late_captures(
        self, since: datetime, rail: RailName | None = None
    ) -> list[tuple[TenantId, PaymentId]]:
        found = [
            (p.late_captured_at, tenant_id, p.payment_id)
            for tenant_id, data in list(self._tenants.items())
            for p in data.payments.values()
            if p.late_captured_at is not None
            and p.late_captured_at >= since
            and rail in (None, p.rail)
        ]
        return [(tenant_id, payment_id) for _, tenant_id, payment_id in sorted(found)]

    def unapproved_payments(self, now: datetime) -> list[tuple[TenantId, PaymentId]]:
        due = [
            (p.approve_by, tenant_id, p.payment_id)
            for tenant_id, data in list(self._tenants.items())
            for p in data.payments.values()
            if p.awaits_payer and p.approve_by is not None and p.approve_by <= now
        ]
        return [(tenant_id, payment_id) for _, tenant_id, payment_id in sorted(due)]

    def pending_refunds(
        self, created_before: datetime, rail: RailName | None = None
    ) -> list[tuple[TenantId, PaymentId, RefundId]]:
        due = [
            (r.created_at, tenant_id, r.payment_id, r.refund_id)
            for tenant_id, data in list(self._tenants.items())
            for r in data.refunds.values()
            if r.status == "pending"
            and r.created_at < created_before
            and rail in (None, data.payments[r.payment_id].rail)
        ]
        return [(t, p, r) for _, t, p, r in sorted(due)]

    def due_debits(
        self, now: datetime, rail: RailName | None = None
    ) -> list[tuple[TenantId, PaymentId]]:
        due = [
            (p.debit_after, tenant_id, p.payment_id)
            for tenant_id, data in list(self._tenants.items())
            for p in data.payments.values()
            if p.debit_due(now) and rail in (None, p.rail)
        ]
        return [(tenant_id, payment_id) for _, tenant_id, payment_id in sorted(due)]

    def notice_ended_by_control(self, tenant_id: TenantId) -> list[PaymentId]:
        data = self._tenants.get(tenant_id)
        if data is None:
            return []
        ended = {
            c.target_id for c in data.demo_controls if c.kind in ("expire_notice", "settle_now")
        }
        return [
            p.payment_id
            for p in data.payments.values()
            if p.payment_id in ended and p.status == "scheduled" and p.rail_payment_id is None
        ]

    def settled_now_by_control(self, tenant_id: TenantId) -> list[PaymentId]:
        data = self._tenants.get(tenant_id)
        if data is None:
            return []
        named = {c.target_id for c in data.demo_controls if c.kind == "settle_now"}
        return sorted(
            p.payment_id
            for p in data.payments.values()
            if p.payment_id in named and p.status == "scheduled" and p.rail_payment_id is not None
        )

    def expired_unresolved_consents(self, expired_before: datetime) -> int:
        return sum(
            1
            for data in list(self._tenants.values())
            for c in list(data.consents.values())
            if c.resolution is None and c.expires_at < expired_before
        )

    def payment_tenant(self, payment_id: PaymentId) -> TenantId | None:
        for tenant_id, data in list(self._tenants.items()):
            if payment_id in data.payments:
                return tenant_id
        return None

    def undelivered(
        self,
        limit: int,
        now: datetime | None = None,
        event_types: AbstractSet[str] | None = None,
    ) -> list[DomainEvent]:
        waiting = [
            event
            for data in list(self._tenants.values())
            for event, done, due in list(data.outbox.values())
            if not done
            and (now is None or due is None or due <= now)
            and (event_types is None or event.event_type in event_types)
        ]
        return sorted(waiting, key=lambda e: (e.occurred_at, e.event_id))[:limit]

    def mark_delivered(self, tenant_id: TenantId, event_id: str, at: datetime) -> None:
        self._outboxed(tenant_id, event_id, done=True, delivered_at=at)

    def retry_later(self, tenant_id: TenantId, event_id: str, at: datetime) -> None:
        self._outboxed(tenant_id, event_id, done=False, due=at, failed=True)

    def give_up(self, tenant_id: TenantId, event_id: str, at: datetime) -> None:
        self._outboxed(tenant_id, event_id, done=True)

    def _outboxed(
        self,
        tenant_id: TenantId,
        event_id: str,
        *,
        done: bool,
        due: datetime | None = None,
        failed: bool = False,
        delivered_at: datetime | None = None,
    ) -> None:
        with self._commit:
            data = self._tenants.get(tenant_id)
            if data is None or event_id not in data.outbox:
                return
            event = data.outbox[event_id][0]
            if failed:
                event = event.model_copy(update={"attempts": event.attempts + 1})
            data.outbox[event_id] = (event, done, due)
            if delivered_at is not None:
                data.delivered[event_id] = delivered_at


# mypy checks the fake matches the ports
_conforms_uow: type[UnitOfWork] = InMemoryUnitOfWork
_conforms_directory: type[TenantDirectory] = InMemoryUnitOfWork
_conforms_bus: type[EventBus] = InMemoryUnitOfWork
_conforms_backlog: type[ConsentBacklog] = InMemoryUnitOfWork
