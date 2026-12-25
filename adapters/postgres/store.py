from collections.abc import Iterator
from collections.abc import Set as AbstractSet
from contextlib import contextmanager
from datetime import date, datetime
from typing import Any, Literal

from sqlalchemy import (
    ColumnElement,
    Connection,
    Engine,
    RowMapping,
    Select,
    and_,
    any_,
    delete,
    func,
    insert,
    null,
    or_,
    select,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError

from adapters.postgres.tables import (
    agents,
    api_keys,
    audit_records,
    consent_links,
    consent_requests,
    consent_resolutions,
    console_sessions,
    console_sign_in_links,
    console_users,
    decision_windows,
    decisions,
    demo_controls,
    disputes,
    evidence_packs,
    idempotency_keys,
    intent_checks,
    live_terms_acceptances,
    mandate_templates,
    mandates,
    model_calls,
    outbox_events,
    payers,
    payments,
    rail_events,
    refunds,
    review_links,
    tenant_chain_heads,
    tenants,
    voids,
    webhook_endpoints,
)
from core.decision_rate import KEEP_WINDOWS
from core.domain.audit import ZERO_HASH, SealedAuditRecord, StoredAuditRow, unseal
from core.domain.consent import (
    Attestation,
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
from core.domain.decisions import AuditRecordId, Decision, DecisionId, PackRef
from core.domain.demo_controls import DemoControl, DemoControlKind
from core.domain.disputes import Dispute, DisputeId, Reviewer, ReviewLink, SignOff
from core.domain.evidence import EvidencePack
from core.domain.idempotency import IdempotencyKey, IdempotencyRecord
from core.domain.intents import IntentCheck, IntentContent, IntentId
from core.domain.live_terms import LiveTermsAcceptance
from core.domain.mandate_templates import MandateTemplate
from core.domain.mandates import (
    ConsentEvidence,
    Mandate,
    MandateId,
    MandateTemplateId,
    RevokedBy,
)
from core.domain.money import Money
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
from core.domain.rails import RailName, RailToken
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


class PostgresTransaction:
    """One database transaction. Every statement filters by this Tenant's id."""

    def __init__(self, conn: Connection, tenant_id: TenantId) -> None:
        self._conn = conn
        self._tenant_id = tenant_id

    @property
    def tenant_id(self) -> TenantId:
        return self._tenant_id

    def add_payer(self, payer: Payer) -> None:
        self._own(payer.tenant_id)
        self._conn.execute(insert(payers).values(**payer.model_dump()))

    def get_payer(self, payer_id: PayerId) -> Payer | None:
        row = self._conn.execute(
            select(payers).where(
                payers.c.tenant_id == self._tenant_id, payers.c.payer_id == payer_id
            )
        ).one_or_none()
        return None if row is None else Payer.model_validate(row._asdict())

    def find_payer_by_external_ref(self, external_ref: str) -> Payer | None:
        row = self._conn.execute(
            select(payers).where(
                payers.c.tenant_id == self._tenant_id, payers.c.external_ref == external_ref
            )
        ).one_or_none()
        return None if row is None else Payer.model_validate(row._asdict())

    def find_agent_by_external_ref(self, external_ref: str) -> Agent | None:
        row = self._conn.execute(
            select(agents).where(
                agents.c.tenant_id == self._tenant_id, agents.c.external_ref == external_ref
            )
        ).one_or_none()
        return None if row is None else Agent.model_validate(row._asdict())

    def list_agents(self) -> list[Agent]:
        rows = self._conn.execute(
            select(agents)
            .where(agents.c.tenant_id == self._tenant_id)
            .order_by(agents.c.created_at, agents.c.agent_id)
        ).all()
        return [Agent.model_validate(r._asdict()) for r in rows]

    def integration_progress(self) -> IntegrationProgress:
        tenant = self._tenant_id
        endpoint = webhook_endpoints.c
        o = outbox_events.c
        registered = (
            select(endpoint.created_at).where(endpoint.tenant_id == tenant).scalar_subquery()
        )
        row = self._conn.execute(
            select(
                select(func.min(decisions.c.decided_at))
                .where(decisions.c.tenant_id == tenant)
                .scalar_subquery()
                .label("first_decision_at"),
                select(func.min(payments.c.created_at))
                .where(payments.c.tenant_id == tenant)
                .scalar_subquery()
                .label("first_payment_at"),
                registered.label("webhook_endpoint_registered_at"),
                select(func.min(o.delivered_at))
                .where(
                    o.tenant_id == tenant,
                    o.event_type.in_(sorted(TENANT_EVENT_TYPES)),
                    o.gave_up.is_(False),
                    o.delivered_at >= registered,
                )
                .scalar_subquery()
                .label("first_webhook_delivered_at"),
            )
        ).one()
        return IntegrationProgress.model_validate(row._asdict())

    def add_agent(self, agent: Agent) -> None:
        self._own(agent.tenant_id)
        self._conn.execute(insert(agents).values(**agent.model_dump()))

    def get_agent(self, agent_id: AgentId) -> Agent | None:
        row = self._conn.execute(
            select(agents).where(
                agents.c.tenant_id == self._tenant_id, agents.c.agent_id == agent_id
            )
        ).one_or_none()
        return None if row is None else Agent.model_validate(row._asdict())

    def set_agent_status(self, agent_id: AgentId, status: AgentStatus) -> Agent | None:
        row = self._conn.execute(
            update(agents)
            .where(agents.c.tenant_id == self._tenant_id, agents.c.agent_id == agent_id)
            .values(status=status)
            .returning(*agents.c)
        ).one_or_none()
        return None if row is None else Agent.model_validate(row._asdict())

    def add_mandate(self, mandate: Mandate) -> None:
        self._own(mandate.tenant_id)
        self._conn.execute(insert(mandates).values(**_mandate_row(mandate)))

    def get_mandate(self, mandate_id: MandateId) -> Mandate | None:
        row = (
            self._conn.execute(
                select(mandates).where(
                    mandates.c.tenant_id == self._tenant_id, mandates.c.mandate_id == mandate_id
                )
            )
            .mappings()
            .one_or_none()
        )
        return None if row is None else _mandate(row)

    def revoke_mandate(self, mandate_id: MandateId, revoked_by: RevokedBy, at: datetime) -> bool:
        result = self._conn.execute(
            update(mandates)
            .where(
                mandates.c.tenant_id == self._tenant_id,
                mandates.c.mandate_id == mandate_id,
                mandates.c.revoked_at.is_(None),
            )
            .values(revoked_by=revoked_by, revoked_at=at)
        )
        return result.rowcount == 1

    def list_mandates(
        self, payer_id: PayerId, limit: int, before: tuple[datetime, MandateId] | None
    ) -> list[Mandate]:
        query = select(mandates).where(
            mandates.c.tenant_id == self._tenant_id, mandates.c.payer_id == payer_id
        )
        if before is not None:
            query = query.where(tuple_(mandates.c.created_at, mandates.c.mandate_id) < before)
        query = query.order_by(mandates.c.created_at.desc(), mandates.c.mandate_id.desc())
        return [_mandate(r) for r in self._conn.execute(query.limit(limit)).mappings()]

    def add_mandate_template(self, template: MandateTemplate) -> bool:
        self._own(template.tenant_id)
        taken = self._conn.execute(
            select(mandate_templates.c.template_id).where(
                mandate_templates.c.tenant_id == self._tenant_id,
                mandate_templates.c.name == template.name,
            )
        ).first()
        if taken:
            return False
        self._conn.execute(insert(mandate_templates).values(**_template_row(template)))
        return True

    def get_mandate_template(self, template_id: MandateTemplateId) -> MandateTemplate | None:
        return self._template_where(mandate_templates.c.template_id == template_id)

    def find_mandate_template(self, name: str) -> MandateTemplate | None:
        return self._template_where(mandate_templates.c.name == name)

    def _template_where(self, condition: ColumnElement[bool]) -> MandateTemplate | None:
        row = (
            self._conn.execute(
                select(mandate_templates).where(
                    mandate_templates.c.tenant_id == self._tenant_id, condition
                )
            )
            .mappings()
            .one_or_none()
        )
        return None if row is None else _template(row)

    def list_mandate_templates(self) -> list[MandateTemplate]:
        rows = self._conn.execute(
            select(mandate_templates)
            .where(mandate_templates.c.tenant_id == self._tenant_id)
            .order_by(mandate_templates.c.created_at, mandate_templates.c.template_id)
        ).mappings()
        return [_template(r) for r in rows]

    def fitting_mandates(
        self, payer_ref: str, agent_id: AgentId, currency: str, now: datetime, limit: int
    ) -> list[Mandate]:
        query = (
            select(mandates)
            .join(
                payers,
                and_(
                    payers.c.tenant_id == mandates.c.tenant_id,
                    payers.c.payer_id == mandates.c.payer_id,
                ),
            )
            .where(
                mandates.c.tenant_id == self._tenant_id,
                payers.c.external_ref == payer_ref,
                mandates.c.currency == currency,
                any_(mandates.c.allowed_agent_ids) == agent_id,
                mandates.c.revoked_at.is_(None),
                mandates.c.valid_from <= now,
                mandates.c.expires_at > now,
            )
            .order_by(mandates.c.created_at, mandates.c.mandate_id)
            .limit(limit)
        )
        return [_mandate(r) for r in self._conn.execute(query).mappings()]

    def lock_mandate(self, mandate_id: MandateId) -> Mandate | None:
        row = (
            self._conn.execute(
                select(mandates)
                .where(mandates.c.tenant_id == self._tenant_id, mandates.c.mandate_id == mandate_id)
                .with_for_update()
            )
            .mappings()
            .one_or_none()
        )
        return None if row is None else _mandate(row)

    def add_decision(self, decision: Decision) -> None:
        self._own(decision.tenant_id)
        self._conn.execute(
            insert(decisions).values(
                tenant_id=decision.tenant_id,
                decision_id=decision.decision_id,
                mandate_id=decision.mandate_id,
                agent_id=decision.agent_id,
                merchant_id=decision.merchant_id,
                amount_minor=decision.amount.minor,
                currency=decision.amount.currency,
                outcome=decision.outcome,
                reason_codes=list(decision.reason_codes),
                risk_tier=decision.risk_tier,
                pack_id=decision.policy_pack.id,
                pack_version=decision.policy_pack.version,
                pack_hash=decision.policy_pack.hash,
                audit_record_id=decision.audit_record_id,
                decided_at=decision.decided_at,
            )
        )

    def _spend_parts(self, mandate_id: MandateId, start: datetime, end: datetime) -> Select[Any]:
        """One query for the minor units spent in [start, end): allowed Decisions plus
        approved step_ups, each leaving out Voided ones and processed Refunds."""
        d, r, v = decisions.c, consent_resolutions.c, voids.c
        not_voided = ~(
            select(v.decision_id)
            .where(v.tenant_id == d.tenant_id, v.decision_id == d.decision_id)
            .exists()
        )
        # Processed Refunds come off the Decision they refund, in the month it counts.
        refunded = (
            select(func.coalesce(func.sum(refunds.c.amount_minor), 0))
            .where(
                refunds.c.tenant_id == d.tenant_id,
                refunds.c.decision_id == d.decision_id,
                refunds.c.status == "processed",
            )
            .scalar_subquery()
        )
        counted = func.coalesce(func.sum(d.amount_minor - refunded), 0)
        allowed = select(counted).where(
            d.tenant_id == self._tenant_id,
            d.mandate_id == mandate_id,
            d.outcome == "allow",
            d.decided_at >= start,
            d.decided_at < end,
            not_voided,
        )
        approved = (
            select(counted)
            .select_from(
                consent_resolutions.join(
                    decisions, and_(d.tenant_id == r.tenant_id, d.decision_id == r.decision_id)
                )
            )
            .where(
                r.tenant_id == self._tenant_id,
                d.mandate_id == mandate_id,
                r.status == "approved",
                r.resolved_at >= start,
                r.resolved_at < end,
                not_voided,
            )
        )
        return select(allowed.scalar_subquery() + approved.scalar_subquery())

    def allowed_spend(self, mandate_id: MandateId, start: datetime, end: datetime) -> int:
        return int(self._conn.execute(self._spend_parts(mandate_id, start, end)).scalar_one())

    def decision_history(
        self,
        mandate_id: MandateId,
        month: tuple[datetime, datetime],
        velocity: tuple[datetime, datetime] | None,
        merchant: tuple[PayerId, str] | None,
    ) -> DecisionHistory:
        # One statement for what used to be four; it reads the same rows.
        columns: list[ColumnElement[Any]] = [
            self._spend_parts(mandate_id, *month).scalar_subquery()
        ]
        columns.append(
            select(func.count())
            .where(
                decisions.c.tenant_id == self._tenant_id,
                decisions.c.mandate_id == mandate_id,
                decisions.c.decided_at > velocity[0],
                decisions.c.decided_at <= velocity[1],
            )
            .scalar_subquery()
            if velocity is not None
            else null()
        )
        columns.append(
            select(decisions.c.decision_id)
            .join(
                mandates,
                (mandates.c.tenant_id == decisions.c.tenant_id)
                & (mandates.c.mandate_id == decisions.c.mandate_id),
            )
            .where(
                decisions.c.tenant_id == self._tenant_id,
                decisions.c.merchant_id == merchant[1],
                decisions.c.outcome == "allow",
                mandates.c.payer_id == merchant[0],
                ~select(voids.c.decision_id)
                .where(
                    voids.c.tenant_id == decisions.c.tenant_id,
                    voids.c.decision_id == decisions.c.decision_id,
                )
                .exists(),
            )
            .exists()
            if merchant is not None
            else null()
        )
        row = self._conn.execute(select(*columns)).one()
        spent, count, paid = row[0], row[1], row[2]
        return DecisionHistory(
            spent_minor=int(spent),
            velocity_count=None if count is None else int(count),
            merchant_paid=None if paid is None else bool(paid),
        )

    def add_consent_request(self, consent: ConsentRequest) -> None:
        self._own(consent.tenant_id)
        row = consent.model_dump(exclude={"resolution"})
        self._conn.execute(insert(consent_requests).values(**row))

    def get_consent_request(self, decision_id: DecisionId) -> ConsentRequest | None:
        query = _consents(self._tenant_id).where(consent_requests.c.decision_id == decision_id)
        row = self._conn.execute(query).mappings().one_or_none()
        return None if row is None else _consent(row)

    def find_consent_request(self, consent_request_id: ConsentRequestId) -> ConsentRequest | None:
        query = _consents(self._tenant_id).where(
            consent_requests.c.consent_request_id == consent_request_id
        )
        row = self._conn.execute(query).mappings().one_or_none()
        return None if row is None else _consent(row)

    def list_consent_requests(
        self,
        status: ConsentStatus | None,
        now: datetime,
        limit: int,
        before: tuple[datetime, ConsentRequestId] | None,
    ) -> list[ConsentRequest]:
        c, r = consent_requests.c, consent_resolutions.c
        query = _consents(self._tenant_id)
        unresolved = r.status.is_(None)
        if status == "pending":
            query = query.where(unresolved, c.expires_at > now)
        elif status == "expired":
            query = query.where(or_(and_(unresolved, c.expires_at <= now), r.status == "expired"))
        elif status is not None:
            query = query.where(r.status == status)
        if before is not None:
            query = query.where(tuple_(c.created_at, c.consent_request_id) < before)
        query = query.order_by(c.created_at.desc(), c.consent_request_id.desc()).limit(limit)
        return [_consent(row) for row in self._conn.execute(query).mappings()]

    def lock_consent_request(self, consent_request_id: ConsentRequestId) -> ConsentRequest | None:
        query = (
            _consents(self._tenant_id)
            .where(consent_requests.c.consent_request_id == consent_request_id)
            .with_for_update(of=consent_requests)
        )
        row = self._conn.execute(query).mappings().one_or_none()
        return None if row is None else _consent(row)

    def add_consent_link(self, link: ConsentLink) -> None:
        self._own(link.tenant_id)
        cl = consent_links.c
        self._conn.execute(
            update(consent_links)
            .where(
                cl.tenant_id == self._tenant_id,
                cl.consent_request_id == link.consent_request_id,
                cl.revoked_at.is_(None),
            )
            .values(revoked_at=link.created_at)
        )
        self._conn.execute(insert(consent_links).values(**link.model_dump()))

    def get_consent_link(self, token_hash: str) -> ConsentLink | None:
        cl = consent_links.c
        row = (
            self._conn.execute(
                select(consent_links).where(
                    cl.tenant_id == self._tenant_id, cl.token_hash == token_hash
                )
            )
            .mappings()
            .one_or_none()
        )
        return None if row is None else ConsentLink.model_validate(dict(row))

    def publish(self, event: DomainEvent) -> None:
        self._own(event.tenant_id)
        self._conn.execute(
            pg_insert(outbox_events)
            .values(
                tenant_id=event.tenant_id,
                event_id=event.event_id,
                event_type=event.event_type,
                occurred_at=event.occurred_at,
                payload=dict(event.payload),
            )
            .on_conflict_do_nothing()
        )

    def add_consent_resolution(self, resolution: ConsentResolution) -> None:
        self._own(resolution.tenant_id)
        a = resolution.attestation
        self._conn.execute(
            insert(consent_resolutions).values(
                tenant_id=resolution.tenant_id,
                consent_request_id=resolution.consent_request_id,
                decision_id=resolution.decision_id,
                status=resolution.status,
                resolved_at=resolution.resolved_at,
                resolved_via=resolution.resolved_via,
                attestation_method=a.method if a else None,
                attestation_reference=a.reference if a else None,
                attestation_captured_at=a.captured_at if a else None,
                audit_record_id=resolution.audit_record_id,
                reason_codes=resolution.reason_codes,
            )
        )

    def add_intent_check(self, check: IntentCheck) -> None:
        self._own(check.tenant_id)
        c = check.content
        self._conn.execute(
            insert(intent_checks).values(
                **check.model_dump(exclude={"content"}),
                merchant_id=c.merchant.id,
                merchant_mcc=c.merchant.mcc,
                quoted_total_minor=c.quoted_total.minor,
                currency=c.quoted_total.currency,
                content=c.canonical(),
            )
        )

    def get_intent_check(self, intent_id: IntentId) -> IntentCheck | None:
        row = (
            self._conn.execute(
                select(intent_checks).where(
                    intent_checks.c.tenant_id == self._tenant_id,
                    intent_checks.c.intent_id == intent_id,
                )
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            return None
        fields = {k: v for k, v in row.items() if k in IntentCheck.model_fields}
        content = IntentContent.model_validate_json(row["content"])
        return IntentCheck.model_validate({**fields, "content": content})

    def add_payment(self, payment: Payment) -> None:
        self._own(payment.tenant_id)
        self._conn.execute(insert(payments).values(**_payment_row(payment)))

    def get_payment(self, payment_id: PaymentId) -> Payment | None:
        return self._payment(payments.c.payment_id == payment_id, lock=False)

    def get_payment_for_decision(self, decision_id: DecisionId) -> Payment | None:
        return self._payment(payments.c.decision_id == decision_id, lock=False)

    def lock_payment(self, payment_id: PaymentId) -> Payment | None:
        return self._payment(payments.c.payment_id == payment_id, lock=True)

    def add_rail_event(self, event: RailEvent) -> None:
        self._own(event.tenant_id)
        self._conn.execute(insert(rail_events).values(**event.model_dump()))

    def get_rail_event(self, event_id: str) -> RailEvent | None:
        row = (
            self._conn.execute(
                select(rail_events).where(
                    rail_events.c.tenant_id == self._tenant_id,
                    rail_events.c.event_id == event_id,
                )
            )
            .mappings()
            .one_or_none()
        )
        return None if row is None else RailEvent.model_validate(dict(row))

    def add_void(self, void: Void) -> None:
        self._own(void.tenant_id)
        self._conn.execute(insert(voids).values(**void.model_dump()))

    def get_void(self, decision_id: DecisionId) -> Void | None:
        row = (
            self._conn.execute(
                select(voids).where(
                    voids.c.tenant_id == self._tenant_id, voids.c.decision_id == decision_id
                )
            )
            .mappings()
            .one_or_none()
        )
        return None if row is None else Void.model_validate(dict(row))

    def add_demo_control(self, control: DemoControl) -> None:
        self._own(control.tenant_id)
        self._conn.execute(insert(demo_controls).values(**control.model_dump()))

    def get_demo_control(self, kind: DemoControlKind, target_id: str) -> DemoControl | None:
        c = demo_controls.c
        row = (
            self._conn.execute(
                select(demo_controls)
                .where(c.tenant_id == self._tenant_id, c.kind == kind, c.target_id == target_id)
                .order_by(c.at, c.control_id)
                .limit(1)
            )
            .mappings()
            .one_or_none()
        )
        return None if row is None else DemoControl.model_validate(dict(row))

    def latest_demo_control(self, kind: DemoControlKind, target_id: str) -> DemoControl | None:
        c = demo_controls.c
        row = (
            self._conn.execute(
                select(demo_controls)
                .where(c.tenant_id == self._tenant_id, c.kind == kind, c.target_id == target_id)
                .order_by(c.at.desc(), c.control_id.desc())
                .limit(1)
            )
            .mappings()
            .one_or_none()
        )
        return None if row is None else DemoControl.model_validate(dict(row))

    def update_payment(self, payment: Payment) -> None:
        self._own(payment.tenant_id)
        row = _payment_row(payment)
        changed = self._conn.execute(
            update(payments)
            .where(
                payments.c.tenant_id == self._tenant_id,
                payments.c.payment_id == payment.payment_id,
            )
            .values(
                status=row["status"],
                rail_payment_id=row["rail_payment_id"],
                failure_code=row["failure_code"],
                debit_after=row["debit_after"],
                upi_address=row["upi_address"],
                debit_sent_at=row["debit_sent_at"],
                late_captured_at=row["late_captured_at"],
                late_capture_rail_payment_id=row["late_capture_rail_payment_id"],
                updated_at=row["updated_at"],
            )
        ).rowcount
        if changed != 1:
            raise ValueError(f"no Payment {payment.payment_id}")

    def _payment(self, where: ColumnElement[bool], *, lock: bool) -> Payment | None:
        query = select(payments).where(payments.c.tenant_id == self._tenant_id, where)
        row = (
            self._conn.execute(query.with_for_update() if lock else query).mappings().one_or_none()
        )
        if row is None:
            return None
        return Payment(
            payment_id=row["payment_id"],
            tenant_id=row["tenant_id"],
            decision_id=row["decision_id"],
            mandate_id=row["mandate_id"],
            amount=Money(minor=row["amount_minor"], currency=row["currency"]),
            rail=row["rail"],
            status=row["status"],
            rail_payment_id=row["rail_payment_id"],
            failure_code=row["failure_code"],
            debit_after=row["debit_after"],
            instrument_kind=row["instrument_kind"],
            approve_by=row["approve_by"],
            upi_address=row["upi_address"],
            debit_sent_at=row["debit_sent_at"],
            late_captured_at=row["late_captured_at"],
            late_capture_rail_payment_id=row["late_capture_rail_payment_id"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def get_webhook_endpoint(self) -> WebhookEndpoint | None:
        query = select(webhook_endpoints).where(webhook_endpoints.c.tenant_id == self._tenant_id)
        row = self._conn.execute(query).mappings().one_or_none()
        return None if row is None else WebhookEndpoint.model_validate(dict(row))

    def save_webhook_endpoint(self, endpoint: WebhookEndpoint) -> None:
        self._own(endpoint.tenant_id)
        values = endpoint.model_dump()
        self._conn.execute(
            pg_insert(webhook_endpoints)
            .values(**values)
            .on_conflict_do_update(
                index_elements=[webhook_endpoints.c.tenant_id],
                set_={k: v for k, v in values.items() if k not in ("tenant_id", "created_at")},
            )
        )

    def get_decision(self, decision_id: DecisionId) -> Decision | None:
        row = (
            self._conn.execute(
                select(decisions).where(
                    decisions.c.tenant_id == self._tenant_id,
                    decisions.c.decision_id == decision_id,
                )
            )
            .mappings()
            .one_or_none()
        )
        return None if row is None else _decision(row)

    def list_related_decisions(
        self, mandate_id: MandateId, agent_id: AgentId, merchant_id: str
    ) -> list[Decision]:
        rows = self._conn.execute(
            select(decisions)
            .where(
                decisions.c.tenant_id == self._tenant_id,
                decisions.c.mandate_id == mandate_id,
                decisions.c.agent_id == agent_id,
                decisions.c.merchant_id == merchant_id,
            )
            .order_by(decisions.c.decided_at, decisions.c.decision_id)
        ).mappings()
        return [_decision(r) for r in rows]

    def list_payer_decisions(self, payer_id: PayerId, merchant_id: str) -> list[Decision]:
        rows = self._conn.execute(
            select(decisions)
            .join(
                mandates,
                (mandates.c.tenant_id == decisions.c.tenant_id)
                & (mandates.c.mandate_id == decisions.c.mandate_id),
            )
            .where(
                decisions.c.tenant_id == self._tenant_id,
                decisions.c.merchant_id == merchant_id,
                mandates.c.payer_id == payer_id,
            )
            .order_by(decisions.c.decided_at, decisions.c.decision_id)
        ).mappings()
        return [_decision(r) for r in rows]

    def add_dispute(self, dispute: Dispute) -> None:
        self._own(dispute.tenant_id)
        self._conn.execute(insert(disputes).values(**_dispute_row(dispute)))

    def get_dispute(self, dispute_id: DisputeId) -> Dispute | None:
        return self._dispute(disputes.c.dispute_id == dispute_id, lock=False)

    def get_dispute_for_payment(self, payment_id: PaymentId) -> Dispute | None:
        return self._dispute(disputes.c.payment_id == payment_id, lock=False)

    def lock_dispute(self, dispute_id: DisputeId) -> Dispute | None:
        return self._dispute(disputes.c.dispute_id == dispute_id, lock=True)

    def _dispute(self, where: ColumnElement[bool], *, lock: bool) -> Dispute | None:
        query = select(disputes).where(disputes.c.tenant_id == self._tenant_id, where)
        row = (
            self._conn.execute(query.with_for_update() if lock else query).mappings().one_or_none()
        )
        return None if row is None else _dispute(row)

    def add_refund(self, refund: Refund) -> None:
        self._own(refund.tenant_id)
        self._conn.execute(insert(refunds).values(**_refund_row(refund)))

    def lock_refund(self, refund_id: RefundId) -> Refund | None:
        row = (
            self._conn.execute(
                select(refunds)
                .where(refunds.c.tenant_id == self._tenant_id, refunds.c.refund_id == refund_id)
                .with_for_update()
            )
            .mappings()
            .one_or_none()
        )
        return None if row is None else _refund(row)

    def update_refund(self, refund: Refund) -> None:
        self._own(refund.tenant_id)
        changed = self._conn.execute(
            update(refunds)
            .where(refunds.c.tenant_id == self._tenant_id, refunds.c.refund_id == refund.refund_id)
            .values(
                status=refund.status,
                rail_refund_id=refund.rail_refund_id,
                failure_code=refund.failure_code,
                updated_at=refund.updated_at,
            )
        ).rowcount
        if changed != 1:
            raise ValueError(f"no Refund {refund.refund_id}")

    def list_refunds(self, payment_id: PaymentId) -> list[Refund]:
        rows = self._conn.execute(
            select(refunds)
            .where(refunds.c.tenant_id == self._tenant_id, refunds.c.payment_id == payment_id)
            .order_by(refunds.c.created_at, refunds.c.refund_id)
        ).mappings()
        return [_refund(r) for r in rows]

    def update_dispute(self, dispute: Dispute) -> None:
        self._own(dispute.tenant_id)
        row = _dispute_row(dispute)
        changed = self._conn.execute(
            update(disputes)
            .where(
                disputes.c.tenant_id == self._tenant_id,
                disputes.c.dispute_id == dispute.dispute_id,
            )
            .values(
                status=row["status"],
                updated_at=row["updated_at"],
                **{column: row[column] for column in _SIGN_OFF_COLUMNS},
            )
        ).rowcount
        if changed != 1:
            raise ValueError(f"no Dispute {dispute.dispute_id}")

    def add_evidence_pack(self, pack: EvidencePack) -> None:
        self._conn.execute(
            insert(evidence_packs).values(
                tenant_id=self._tenant_id,
                dispute_id=pack.dispute_id,
                version=pack.version,
                body=pack.body(),
                bundle_hash=pack.bundle_hash,
                built_at=pack.built_at,
            )
        )

    def add_review_link(self, link: ReviewLink) -> None:
        self._own(link.tenant_id)
        rl = review_links.c
        self._conn.execute(
            update(review_links)
            .where(
                rl.tenant_id == self._tenant_id,
                rl.dispute_id == link.dispute_id,
                rl.revoked_at.is_(None),
            )
            .values(revoked_at=link.created_at)
        )
        self._conn.execute(insert(review_links).values(**_review_link_row(link)))

    def get_review_link(self, token_hash: str) -> ReviewLink | None:
        row = (
            self._conn.execute(
                select(review_links).where(
                    review_links.c.tenant_id == self._tenant_id,
                    review_links.c.token_hash == token_hash,
                )
            )
            .mappings()
            .one_or_none()
        )
        return None if row is None else _review_link(row)

    def use_review_link(self, token_hash: str, at: datetime) -> None:
        self._conn.execute(
            update(review_links)
            .where(
                review_links.c.tenant_id == self._tenant_id,
                review_links.c.token_hash == token_hash,
            )
            .values(used_at=at)
        )

    def evidence_pack_bodies(self, dispute_id: DisputeId) -> list[tuple[int, bytes]]:
        rows = self._conn.execute(
            select(evidence_packs.c.version, evidence_packs.c.body)
            .where(
                evidence_packs.c.tenant_id == self._tenant_id,
                evidence_packs.c.dispute_id == dispute_id,
            )
            .order_by(evidence_packs.c.version)
        )
        return [(int(r.version), bytes(r.body)) for r in rows]

    def get_evidence_pack(self, dispute_id: DisputeId) -> EvidencePack | None:
        row = self._conn.execute(
            select(evidence_packs.c.body)
            .where(
                evidence_packs.c.tenant_id == self._tenant_id,
                evidence_packs.c.dispute_id == dispute_id,
            )
            .order_by(evidence_packs.c.version.desc())
            .limit(1)
        ).one_or_none()
        return None if row is None else EvidencePack.model_validate_json(bytes(row.body))

    def audit_records_for(
        self, decision_ids: AbstractSet[DecisionId], up_to_seq: int
    ) -> list[SealedAuditRecord]:
        if not decision_ids:
            return []
        rows = self._conn.execute(
            select(audit_records.c.body, audit_records.c.record_hash)
            .where(
                audit_records.c.tenant_id == self._tenant_id,
                audit_records.c.decision_id.in_(sorted(decision_ids)),
                audit_records.c.seq <= up_to_seq,
            )
            .order_by(audit_records.c.seq)
        )
        return [unseal(bytes(r.body), r.record_hash) for r in rows]

    def list_rail_events(self, payment_id: PaymentId) -> list[RailEvent]:
        rows = self._conn.execute(
            select(rail_events)
            .where(
                rail_events.c.tenant_id == self._tenant_id,
                rail_events.c.payment_id == payment_id,
            )
            .order_by(rail_events.c.received_at, rail_events.c.event_id)
        ).mappings()
        return [RailEvent.model_validate(dict(r)) for r in rows]

    def count_decision_request(self, window: int) -> int:
        counted = pg_insert(decision_windows).values(
            tenant_id=self._tenant_id, window=window, count=1
        )
        count = self._conn.execute(
            counted.on_conflict_do_update(
                index_elements=["tenant_id", "window"],
                set_={"count": decision_windows.c.count + 1},
            ).returning(decision_windows.c.count)
        ).scalar_one()
        if count == 1:  # a new window: drop this Tenant's counters from long ago
            self._conn.execute(
                delete(decision_windows).where(
                    decision_windows.c.tenant_id == self._tenant_id,
                    decision_windows.c.window < window - KEEP_WINDOWS,
                )
            )
        return int(count)

    def lock_chain_head(self) -> tuple[int, str]:
        # One statement: insert the head if it is missing, or take the row lock by a no-op
        # update, and return the row either way.
        insert_head = pg_insert(tenant_chain_heads).values(
            tenant_id=self._tenant_id, seq=0, record_hash=ZERO_HASH
        )
        row = self._conn.execute(
            insert_head.on_conflict_do_update(
                index_elements=["tenant_id"],
                set_={"tenant_id": insert_head.excluded.tenant_id},
            ).returning(tenant_chain_heads.c.seq, tenant_chain_heads.c.record_hash)
        ).one()
        return int(row.seq), str(row.record_hash)

    def append_audit_record(self, sealed: SealedAuditRecord) -> None:
        record = sealed.record
        self._own(record.tenant_id)
        self._conn.execute(
            insert(audit_records).values(
                tenant_id=record.tenant_id,
                seq=record.seq,
                audit_record_id=record.audit_record_id,
                kind=record.kind,
                decision_id=record.decision_id,
                body=sealed.body,
                prev_hash=record.prev_hash,
                record_hash=sealed.record_hash,
            )
        )
        moved = self._conn.execute(
            update(tenant_chain_heads)
            .where(
                tenant_chain_heads.c.tenant_id == self._tenant_id,
                tenant_chain_heads.c.seq == record.seq - 1,
                tenant_chain_heads.c.record_hash == record.prev_hash,
            )
            .values(seq=record.seq, record_hash=sealed.record_hash)
        )
        if moved.rowcount != 1:
            raise ValueError("Audit record does not follow the chain head")

    def get_audit_record(self, audit_record_id: AuditRecordId) -> SealedAuditRecord | None:
        row = self._conn.execute(
            select(audit_records.c.body, audit_records.c.record_hash).where(
                audit_records.c.tenant_id == self._tenant_id,
                audit_records.c.audit_record_id == audit_record_id,
            )
        ).one_or_none()
        return None if row is None else unseal(bytes(row.body), row.record_hash)

    def read_audit_chain(self) -> tuple[list[StoredAuditRow], tuple[int, str]]:
        rows = self._conn.execute(
            select(audit_records)
            .where(audit_records.c.tenant_id == self._tenant_id)
            .order_by(audit_records.c.seq)
        ).mappings()
        chain = [
            StoredAuditRow(
                seq=r["seq"],
                audit_record_id=r["audit_record_id"],
                kind=r["kind"],
                decision_id=r["decision_id"],
                body=bytes(r["body"]),
                prev_hash=r["prev_hash"],
                record_hash=r["record_hash"],
            )
            for r in rows
        ]
        head = self._conn.execute(
            select(tenant_chain_heads.c.seq, tenant_chain_heads.c.record_hash).where(
                tenant_chain_heads.c.tenant_id == self._tenant_id
            )
        ).one_or_none()
        return chain, (0, ZERO_HASH) if head is None else (int(head.seq), str(head.record_hash))

    def claim_idempotency_key(self, key: IdempotencyKey) -> bool:
        # A transaction-scoped advisory lock: released at commit or rollback, and a second
        # caller gets False at once instead of queueing behind the first. Tenant ids never
        # contain ':', so the first ':' separates tenant from key.
        lock_id = func.hashtextextended(f"{self._tenant_id}:{key}", 0)
        held: bool = self._conn.execute(
            select(func.pg_try_advisory_xact_lock(lock_id))
        ).scalar_one()
        return held

    def get_idempotency_record(self, key: IdempotencyKey) -> IdempotencyRecord | None:
        row = self._conn.execute(
            select(idempotency_keys).where(
                idempotency_keys.c.tenant_id == self._tenant_id, idempotency_keys.c.key == key
            )
        ).one_or_none()
        if row is None:
            return None
        return IdempotencyRecord.model_validate(
            {k: v for k, v in row._asdict().items() if k != "tenant_id"}
        )

    def save_idempotency_record(self, record: IdempotencyRecord) -> None:
        values = {"tenant_id": self._tenant_id, **record.model_dump()}
        statement = pg_insert(idempotency_keys).values(**values)
        self._conn.execute(
            statement.on_conflict_do_update(
                index_elements=["tenant_id", "key"],
                set_={c: statement.excluded[c] for c in values if c not in ("tenant_id", "key")},
            )
        )

    def _own(self, tenant_id: TenantId) -> None:
        if tenant_id != self._tenant_id:
            raise ValueError(f"record for {tenant_id} written in a transaction for another Tenant")


_KEY_COLUMNS = (
    api_keys.c.tenant_id,
    api_keys.c.key_prefix,
    api_keys.c.scopes,
    api_keys.c.created_at,
    api_keys.c.agent_id,
    api_keys.c.revoked_at,
)


def _key_details(row: Any) -> ApiKeyDetails:
    return ApiKeyDetails(
        tenant_id=TenantId(row.tenant_id),
        key_prefix=row.key_prefix,
        scopes=frozenset(row.scopes),
        created_at=row.created_at,
        agent_id=None if row.agent_id is None else AgentId(row.agent_id),
        revoked_at=row.revoked_at,
    )


class PostgresStore:
    """The UnitOfWork and TenantDirectory backed by Postgres."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    @contextmanager
    def transaction(self, tenant_id: TenantId) -> Iterator[PostgresTransaction]:
        with self._engine.begin() as conn:
            yield PostgresTransaction(conn, tenant_id)

    @contextmanager
    def _read(self) -> Iterator[Connection]:
        """A read that ends in COMMIT, never `engine.connect()`: the ROLLBACK that ends a
        `connect()` makes psycopg forget every statement prepared on the connection (ADR-0038)."""
        with self._engine.begin() as conn:
            yield conn

    def create_tenant(self, tenant_id: TenantId, name: str, created_at: datetime) -> None:
        with self._engine.begin() as conn:
            conn.execute(
                insert(tenants).values(tenant_id=tenant_id, name=name, created_at=created_at)
            )

    def add_api_key(
        self,
        tenant_id: TenantId,
        key_prefix: str,
        key_hash: str,
        scopes: AbstractSet[ApiKeyScope],
        created_at: datetime,
        agent_id: AgentId | None = None,
    ) -> bool:
        with self._engine.begin() as conn:
            exists = conn.execute(
                select(tenants.c.tenant_id).where(tenants.c.tenant_id == tenant_id)
            ).scalar_one_or_none()
            if exists is None:
                return False
            if (
                agent_id is not None
                and not conn.execute(
                    select(agents.c.agent_id).where(
                        agents.c.tenant_id == tenant_id, agents.c.agent_id == agent_id
                    )
                ).first()
            ):
                return False
            conn.execute(
                insert(api_keys).values(
                    key_hash=key_hash,
                    tenant_id=tenant_id,
                    key_prefix=key_prefix,
                    scopes=sorted(scopes),
                    created_at=created_at,
                    agent_id=agent_id,
                )
            )
        return True

    def api_key(self, key_hash: str) -> ApiKeyGrant | None:
        with self._read() as conn:
            row = conn.execute(
                select(api_keys.c.tenant_id, api_keys.c.scopes, api_keys.c.agent_id).where(
                    api_keys.c.key_hash == key_hash, api_keys.c.revoked_at.is_(None)
                )
            ).one_or_none()
        if row is None:
            return None
        return ApiKeyGrant(
            tenant_id=TenantId(row.tenant_id),
            scopes=frozenset(row.scopes),
            agent_id=None if row.agent_id is None else AgentId(row.agent_id),
        )

    def api_key_details(self, tenant_id: TenantId, key_hash: str) -> ApiKeyDetails | None:
        query = select(*_KEY_COLUMNS).where(
            api_keys.c.tenant_id == tenant_id,
            api_keys.c.key_hash == key_hash,
            api_keys.c.revoked_at.is_(None),
        )
        with self._read() as conn:
            row = conn.execute(query).one_or_none()
        return None if row is None else _key_details(row)

    def list_api_keys(self, tenant_id: TenantId) -> list[ApiKeyDetails]:
        query = (
            select(*_KEY_COLUMNS)
            .where(api_keys.c.tenant_id == tenant_id)
            .order_by(api_keys.c.created_at, api_keys.c.key_prefix)
        )
        with self._read() as conn:
            return [_key_details(row) for row in conn.execute(query)]

    def revoke_api_key(
        self, tenant_id: TenantId, key_prefix: str, at: datetime
    ) -> ApiKeyDetails | Literal["not_found", "ambiguous"]:
        named = (api_keys.c.tenant_id == tenant_id) & (api_keys.c.key_prefix == key_prefix)
        with self._engine.begin() as conn:
            rows = conn.execute(select(*_KEY_COLUMNS).where(named).with_for_update()).all()
            if not rows:
                return "not_found"
            if len(rows) > 1:
                return "ambiguous"
            row = rows[0]
            if row.revoked_at is not None:
                return _key_details(row)
            conn.execute(update(api_keys).where(named).values(revoked_at=at))
        return _key_details(row).model_copy(update={"revoked_at": at})

    def add_console_user(self, user: ConsoleUser) -> bool:
        with self._engine.begin() as conn:
            exists = conn.execute(
                select(tenants.c.tenant_id).where(tenants.c.tenant_id == user.tenant_id)
            ).scalar_one_or_none()
            if exists is None:
                return False
            inserted = conn.execute(
                pg_insert(console_users)
                .values(**user.model_dump())
                .on_conflict_do_nothing(index_elements=[console_users.c.email])
                .returning(console_users.c.user_id)
            ).first()
        return inserted is not None

    def console_user_by_email(self, email: str) -> ConsoleUser | None:
        with self._read() as conn:
            row = (
                conn.execute(select(console_users).where(console_users.c.email == email))
                .mappings()
                .one_or_none()
            )
        return None if row is None else ConsoleUser.model_validate(dict(row))

    def add_sign_in_link(self, link: SignInLink) -> None:
        links = console_sign_in_links
        with self._engine.begin() as conn:
            # Lock the user, so two sign-ins at once leave one live link, not two.
            conn.execute(
                select(console_users.c.user_id)
                .where(
                    console_users.c.tenant_id == link.tenant_id,
                    console_users.c.user_id == link.user_id,
                )
                .with_for_update()
            )
            conn.execute(
                update(links)
                .where(
                    links.c.tenant_id == link.tenant_id,
                    links.c.user_id == link.user_id,
                    links.c.used_at.is_(None),
                    links.c.revoked_at.is_(None),
                )
                .values(revoked_at=link.created_at)
            )
            conn.execute(insert(links).values(**link.model_dump()))

    def redeem_sign_in_link(self, token_hash: str, now: datetime) -> ConsoleUser | None:
        links = console_sign_in_links
        with self._engine.begin() as conn:
            used = conn.execute(
                update(links)
                .where(
                    links.c.token_hash == token_hash,
                    links.c.used_at.is_(None),
                    links.c.revoked_at.is_(None),
                    links.c.expires_at > now,
                )
                .values(used_at=now)
                .returning(links.c.tenant_id, links.c.user_id)
            ).first()
            if used is None:
                return None
            row = (
                conn.execute(
                    select(console_users).where(
                        console_users.c.tenant_id == used.tenant_id,
                        console_users.c.user_id == used.user_id,
                    )
                )
                .mappings()
                .one()
            )
        return ConsoleUser.model_validate(dict(row))

    def add_console_session(self, session: ConsoleSession) -> None:
        with self._engine.begin() as conn:
            conn.execute(insert(console_sessions).values(**session.model_dump()))

    def console_session(self, token_hash: str, now: datetime) -> ConsoleSessionGrant | None:
        query = (
            select(
                console_users.c.tenant_id,
                console_users.c.user_id,
                console_users.c.email,
                console_users.c.role,
                console_sessions.c.expires_at,
            )
            .join(
                console_users,
                and_(
                    console_users.c.tenant_id == console_sessions.c.tenant_id,
                    console_users.c.user_id == console_sessions.c.user_id,
                ),
            )
            .where(
                console_sessions.c.token_hash == token_hash,
                console_sessions.c.ended_at.is_(None),
                console_sessions.c.expires_at > now,
            )
        )
        with self._read() as conn:
            row = conn.execute(query).mappings().one_or_none()
        return None if row is None else ConsoleSessionGrant.model_validate(dict(row))

    def end_console_session(self, token_hash: str, now: datetime) -> bool:
        with self._engine.begin() as conn:
            ended = conn.execute(
                update(console_sessions)
                .where(
                    console_sessions.c.token_hash == token_hash,
                    console_sessions.c.ended_at.is_(None),
                )
                .values(ended_at=now)
                .returning(console_sessions.c.token_hash)
            ).first()
        return ended is not None

    def accept_live_terms(self, acceptance: LiveTermsAcceptance) -> LiveTermsAcceptance:
        row = acceptance.model_dump(exclude={"email"})
        with self._engine.begin() as conn:
            conn.execute(pg_insert(live_terms_acceptances).values(**row).on_conflict_do_nothing())
        stood = self.live_terms_acceptance(acceptance.tenant_id, acceptance.version)
        if stood is None:
            raise RuntimeError(f"Live terms acceptance for {acceptance.tenant_id} not stored")
        return stood

    def live_terms_acceptance(
        self, tenant_id: TenantId, version: str
    ) -> LiveTermsAcceptance | None:
        a = live_terms_acceptances.c
        query = (
            select(
                a.tenant_id,
                a.version,
                a.terms_hash,
                a.user_id,
                a.accepted_at,
                console_users.c.email,
            )
            .join(
                console_users,
                (console_users.c.tenant_id == a.tenant_id) & (console_users.c.user_id == a.user_id),
            )
            .where(a.tenant_id == tenant_id, a.version == version)
        )
        with self._read() as conn:
            row = conn.execute(query).mappings().one_or_none()
        return None if row is None else LiveTermsAcceptance.model_validate(dict(row))

    def create_sandbox(self, seed: SandboxSeed) -> bool:
        try:
            with self._engine.begin() as conn:
                taken = conn.execute(
                    select(console_users.c.user_id).where(console_users.c.email == seed.owner.email)
                ).first()
                if taken:
                    return False
                conn.execute(
                    insert(tenants).values(
                        tenant_id=seed.tenant_id,
                        name=seed.company,
                        created_at=seed.created_at,
                        sandbox=True,
                    )
                )
                conn.execute(insert(console_users).values(**seed.owner.model_dump()))
                tx = PostgresTransaction(conn, seed.tenant_id)
                tx.add_payer(seed.payer)
                tx.add_agent(seed.agent)
                tx.add_mandate_template(seed.template)
                tx.add_mandate(seed.mandate)
        except IntegrityError:
            # Another signup with the same email won the race; its transaction is the one kept.
            return False
        return True

    def sandboxes_created_since(self, since: datetime) -> int:
        with self._read() as conn:
            count: int = conn.execute(
                select(func.count())
                .select_from(tenants)
                .where(tenants.c.sandbox, tenants.c.created_at >= since)
            ).scalar_one()
        return count

    def tenant_profile(self, tenant_id: TenantId) -> TenantProfile | None:
        with self._read() as conn:
            row = conn.execute(
                select(tenants.c.sandbox, tenants.c.disabled_at).where(
                    tenants.c.tenant_id == tenant_id
                )
            ).one_or_none()
        if row is None:
            return None
        return TenantProfile(tenant_id=tenant_id, sandbox=row.sandbox, disabled_at=row.disabled_at)

    def claim_sandbox_keys(self, tenant_id: TenantId, at: datetime) -> bool:
        with self._engine.begin() as conn:
            claimed = conn.execute(
                update(tenants)
                .where(
                    tenants.c.tenant_id == tenant_id,
                    tenants.c.sandbox,
                    tenants.c.disabled_at.is_(None),
                    tenants.c.sandbox_keys_issued_at.is_(None),
                )
                .values(sandbox_keys_issued_at=at)
                .returning(tenants.c.tenant_id)
            ).first()
        return claimed is not None

    def idle_sandboxes(self, since: datetime) -> list[TenantId]:
        recent = (
            select(decisions.c.tenant_id)
            .where(decisions.c.tenant_id == tenants.c.tenant_id, decisions.c.decided_at >= since)
            .exists()
        )
        query = (
            select(tenants.c.tenant_id)
            .where(
                tenants.c.sandbox,
                tenants.c.disabled_at.is_(None),
                tenants.c.created_at < since,
                ~recent,
            )
            .order_by(tenants.c.created_at, tenants.c.tenant_id)
        )
        with self._read() as conn:
            return [TenantId(t) for t in conn.execute(query).scalars()]

    def disable_tenant(self, tenant_id: TenantId, at: datetime) -> int:
        with self._engine.begin() as conn:
            conn.execute(
                update(tenants)
                .where(tenants.c.tenant_id == tenant_id, tenants.c.disabled_at.is_(None))
                .values(disabled_at=at)
            )
            revoked = conn.execute(
                update(api_keys)
                .where(api_keys.c.tenant_id == tenant_id, api_keys.c.revoked_at.is_(None))
                .values(revoked_at=at)
                .returning(api_keys.c.key_hash)
            ).all()
        return len(revoked)

    def consent_link(self, token_hash: str) -> ConsentLink | None:
        query = select(consent_links).where(consent_links.c.token_hash == token_hash)
        with self._read() as conn:
            row = conn.execute(query).mappings().one_or_none()
        return None if row is None else ConsentLink.model_validate(dict(row))

    def review_link(self, token_hash: str) -> ReviewLink | None:
        query = select(review_links).where(review_links.c.token_hash == token_hash)
        with self._read() as conn:
            row = conn.execute(query).mappings().one_or_none()
        return None if row is None else _review_link(row)

    def take_model_call(self, tenant_id: TenantId, purpose: str, day: date, limit: int) -> bool:
        if limit <= 0:
            return False
        c = model_calls.c
        # One statement, so two parallel calls can't both take the last one.
        statement = (
            pg_insert(model_calls)
            .values(tenant_id=tenant_id, purpose=purpose, day=day, calls=1)
            .on_conflict_do_update(
                index_elements=[c.tenant_id, c.purpose, c.day],
                set_={"calls": c.calls + 1},
                where=c.calls < limit,
            )
            .returning(c.calls)
        )
        with self._engine.begin() as conn:
            return conn.execute(statement).first() is not None

    def scheduled_payments(
        self, created_before: datetime, now: datetime, rail: RailName | None = None
    ) -> list[tuple[TenantId, PaymentId]]:
        p = payments.c
        query = (
            select(p.tenant_id, p.payment_id)
            .where(
                p.status == "scheduled",
                # One-time UPI reaches the rail at the Payer's collect, not when it is made.
                or_(
                    and_(p.instrument_kind != "upi_once", p.created_at < created_before),
                    and_(p.instrument_kind == "upi_once", p.updated_at < created_before),
                ),
                or_(p.debit_after.is_(None), p.debit_after <= now),
                # Not a one-time UPI Payment still waiting for the Payer.
                or_(p.instrument_kind != "upi_once", p.upi_address.is_not(None)),
            )
            .order_by(p.created_at, p.payment_id)
        )
        if rail is not None:
            query = query.where(p.rail == rail)
        with self._read() as conn:
            rows = conn.execute(query).all()
        return [(TenantId(t), PaymentId(i)) for t, i in rows]

    def late_captures(
        self, since: datetime, rail: RailName | None = None
    ) -> list[tuple[TenantId, PaymentId]]:
        p = payments.c
        query = (
            select(p.tenant_id, p.payment_id)
            .where(p.late_captured_at.is_not(None), p.late_captured_at >= since)
            .order_by(p.late_captured_at, p.payment_id)
        )
        if rail is not None:
            query = query.where(p.rail == rail)
        with self._read() as conn:
            rows = conn.execute(query).all()
        return [(TenantId(t), PaymentId(i)) for t, i in rows]

    def unapproved_payments(self, now: datetime) -> list[tuple[TenantId, PaymentId]]:
        p = payments.c
        query = (
            select(p.tenant_id, p.payment_id)
            .where(
                p.status == "scheduled",
                p.instrument_kind == "upi_once",
                p.upi_address.is_(None),
                p.approve_by <= now,
            )
            .order_by(p.approve_by, p.payment_id)
        )
        with self._read() as conn:
            rows = conn.execute(query).all()
        return [(TenantId(t), PaymentId(i)) for t, i in rows]

    def pending_refunds(
        self, created_before: datetime, rail: RailName | None = None
    ) -> list[tuple[TenantId, PaymentId, RefundId]]:
        r, p = refunds.c, payments.c
        query = (
            select(r.tenant_id, r.payment_id, r.refund_id)
            .where(r.status == "pending", r.created_at < created_before)
            .order_by(r.created_at, r.refund_id)
        )
        if rail is not None:
            query = query.join(
                payments, (p.tenant_id == r.tenant_id) & (p.payment_id == r.payment_id)
            ).where(p.rail == rail)
        with self._read() as conn:
            rows = conn.execute(query).all()
        return [(TenantId(t), PaymentId(p), RefundId(i)) for t, p, i in rows]

    def due_debits(
        self, now: datetime, rail: RailName | None = None
    ) -> list[tuple[TenantId, PaymentId]]:
        p = payments.c
        query = (
            select(p.tenant_id, p.payment_id)
            .where(
                p.status == "scheduled",
                p.rail_payment_id.is_(None),
                p.debit_after <= now,
            )
            .order_by(p.debit_after, p.payment_id)
        )
        if rail is not None:
            query = query.where(p.rail == rail)
        with self._read() as conn:
            rows = conn.execute(query).all()
        return [(TenantId(t), PaymentId(i)) for t, i in rows]

    def notice_ended_by_control(self, tenant_id: TenantId) -> list[PaymentId]:
        p, c = payments.c, demo_controls.c
        query = (
            select(p.payment_id)
            .join(demo_controls, (c.tenant_id == p.tenant_id) & (c.target_id == p.payment_id))
            .where(
                p.tenant_id == tenant_id,
                c.kind.in_(("expire_notice", "settle_now")),
                p.status == "scheduled",
                p.rail_payment_id.is_(None),
            )
            .distinct()
            .order_by(p.payment_id)
        )
        with self._read() as conn:
            rows = conn.execute(query).all()
        return [PaymentId(i) for (i,) in rows]

    def settled_now_by_control(self, tenant_id: TenantId) -> list[PaymentId]:
        p, c = payments.c, demo_controls.c
        query = (
            select(p.payment_id)
            .join(demo_controls, (c.tenant_id == p.tenant_id) & (c.target_id == p.payment_id))
            .where(
                p.tenant_id == tenant_id,
                c.kind == "settle_now",
                p.status == "scheduled",
                p.rail_payment_id.is_not(None),
            )
            .distinct()
            .order_by(p.payment_id)
        )
        with self._read() as conn:
            rows = conn.execute(query).all()
        return [PaymentId(i) for (i,) in rows]

    def expired_unresolved_consents(self, expired_before: datetime) -> int:
        r, s = consent_requests.c, consent_resolutions.c
        resolved = (
            select(s.consent_request_id)
            .where(s.tenant_id == r.tenant_id, s.consent_request_id == r.consent_request_id)
            .exists()
        )
        query = (
            select(func.count())
            .select_from(consent_requests)
            .where(r.expires_at < expired_before, ~resolved)
        )
        with self._read() as conn:
            return int(conn.execute(query).scalar_one())

    def payment_tenant(self, payment_id: PaymentId) -> TenantId | None:
        query = select(payments.c.tenant_id).where(payments.c.payment_id == payment_id)
        with self._read() as conn:
            found = conn.execute(query).scalars().all()
        # Payment ids are random, so two Tenants never share one; refuse to guess if they do.
        return TenantId(found[0]) if len(found) == 1 else None

    def undelivered(
        self,
        limit: int,
        now: datetime | None = None,
        event_types: AbstractSet[str] | None = None,
    ) -> list[DomainEvent]:
        o = outbox_events.c
        due = [] if now is None else [or_(o.next_attempt_at.is_(None), o.next_attempt_at <= now)]
        kinds = [] if event_types is None else [o.event_type.in_(sorted(event_types))]
        query = (
            select(outbox_events)
            .where(o.delivered_at.is_(None), *due, *kinds)
            .order_by(o.occurred_at, o.event_id)
            .limit(limit)
        )
        with self._read() as conn:
            rows = conn.execute(query).mappings().all()
        return [
            DomainEvent(
                event_id=r["event_id"],
                tenant_id=TenantId(r["tenant_id"]),
                event_type=r["event_type"],
                occurred_at=r["occurred_at"],
                payload=r["payload"],
                attempts=r["attempts"],
            )
            for r in rows
        ]

    def mark_delivered(self, tenant_id: TenantId, event_id: str, at: datetime) -> None:
        o = outbox_events.c
        with self._engine.begin() as conn:
            conn.execute(
                update(outbox_events)
                .where(o.tenant_id == tenant_id, o.event_id == event_id)
                .values(delivered_at=at)
            )

    def retry_later(self, tenant_id: TenantId, event_id: str, at: datetime) -> None:
        o = outbox_events.c
        with self._engine.begin() as conn:
            conn.execute(
                update(outbox_events)
                .where(o.tenant_id == tenant_id, o.event_id == event_id)
                .values(attempts=o.attempts + 1, next_attempt_at=at)
            )

    def give_up(self, tenant_id: TenantId, event_id: str, at: datetime) -> None:
        o = outbox_events.c
        with self._engine.begin() as conn:
            conn.execute(
                update(outbox_events)
                .where(o.tenant_id == tenant_id, o.event_id == event_id)
                .values(delivered_at=at, gave_up=True)
            )


def _review_link_row(link: ReviewLink) -> dict[str, object]:
    row = link.model_dump(exclude={"reviewer"})
    return row | {"reviewer_id": link.reviewer.id, "reviewer_name": link.reviewer.name}


def _review_link(row: RowMapping) -> ReviewLink:
    fields = {k: v for k, v in row.items() if k in ReviewLink.model_fields}
    reviewer = Reviewer(id=row["reviewer_id"], name=row["reviewer_name"])
    return ReviewLink.model_validate(fields | {"reviewer": reviewer})


_SIGN_OFF_COLUMNS = (
    "reviewer_id",
    "reviewer_name",
    "signed_off_version",
    "signed_off_pack_hash",
    "signed_off_at",
)


def _dispute_row(dispute: Dispute) -> dict[str, object]:
    row = dispute.model_dump(exclude={"sign_off"})
    signed = dispute.sign_off
    return row | {
        "reviewer_id": signed.reviewer.id if signed else None,
        "reviewer_name": signed.reviewer.name if signed else None,
        "signed_off_version": signed.pack_version if signed else None,
        "signed_off_pack_hash": signed.pack_hash if signed else None,
        "signed_off_at": signed.signed_off_at if signed else None,
    }


def _dispute(row: RowMapping) -> Dispute:
    fields = {k: v for k, v in row.items() if k in Dispute.model_fields}
    sign_off = None
    if row["signed_off_at"] is not None:
        sign_off = SignOff(
            reviewer=Reviewer(id=row["reviewer_id"], name=row["reviewer_name"]),
            pack_version=row["signed_off_version"],
            pack_hash=row["signed_off_pack_hash"],
            signed_off_at=row["signed_off_at"],
        )
    return Dispute.model_validate(fields | {"sign_off": sign_off})


def _decision(row: RowMapping) -> Decision:
    return Decision(
        decision_id=row["decision_id"],
        tenant_id=row["tenant_id"],
        mandate_id=row["mandate_id"],
        agent_id=row["agent_id"],
        merchant_id=row["merchant_id"],
        amount=Money(minor=row["amount_minor"], currency=row["currency"]),
        outcome=row["outcome"],
        reason_codes=tuple(row["reason_codes"]),
        risk_tier=row["risk_tier"],
        policy_pack=PackRef(id=row["pack_id"], version=row["pack_version"], hash=row["pack_hash"]),
        audit_record_id=row["audit_record_id"],
        decided_at=row["decided_at"],
    )


def _consents(tenant_id: TenantId) -> Select[tuple[object, ...]]:
    """A Tenant's Consent requests, each joined to its resolution if it has one."""
    c, r = consent_requests.c, consent_resolutions.c
    joined = consent_requests.outerjoin(
        consent_resolutions,
        and_(r.tenant_id == c.tenant_id, r.consent_request_id == c.consent_request_id),
    )
    return (
        select(
            c.consent_request_id,
            c.tenant_id,
            c.decision_id,
            c.created_at,
            c.expires_at,
            r.status,
            r.resolved_at,
            r.resolved_via,
            r.attestation_method,
            r.attestation_reference,
            r.attestation_captured_at,
            r.audit_record_id,
            r.reason_codes,
        )
        .select_from(joined)
        .where(c.tenant_id == tenant_id)
    )


def _consent(row: RowMapping) -> ConsentRequest:
    resolution = None
    if row["status"] is not None:
        attestation = None
        if row["attestation_method"] is not None:
            attestation = Attestation(
                method=row["attestation_method"],
                reference=row["attestation_reference"],
                captured_at=row["attestation_captured_at"],
            )
        resolution = ConsentResolution(
            consent_request_id=row["consent_request_id"],
            tenant_id=row["tenant_id"],
            decision_id=row["decision_id"],
            status=row["status"],
            resolved_at=row["resolved_at"],
            resolved_via=row["resolved_via"],
            attestation=attestation,
            audit_record_id=row["audit_record_id"],
            reason_codes=None if row["reason_codes"] is None else tuple(row["reason_codes"]),
        )
    return ConsentRequest(
        consent_request_id=row["consent_request_id"],
        tenant_id=row["tenant_id"],
        decision_id=row["decision_id"],
        created_at=row["created_at"],
        expires_at=row["expires_at"],
        resolution=resolution,
    )


def _mandate_row(m: Mandate) -> dict[str, object]:
    return {
        "tenant_id": m.tenant_id,
        "mandate_id": m.mandate_id,
        "payer_id": m.payer_id,
        "allowed_agent_ids": list(m.allowed_agent_ids),
        "currency": m.currency,
        "per_txn_cap_minor": m.per_txn_cap.minor,
        "monthly_cap_minor": m.monthly_cap.minor,
        "allowed_mccs": list(m.allowed_mccs),
        "valid_from": m.valid_from,
        "expires_at": m.expires_at,
        "supersedes": m.supersedes,
        "consent_method": m.consent_evidence.method,
        "consent_reference": m.consent_evidence.reference,
        "consent_captured_at": m.consent_evidence.captured_at,
        "created_at": m.created_at,
        "revoked_by": m.revoked_by,
        "revoked_at": m.revoked_at,
        "rail": m.rail_token.rail if m.rail_token else None,
        "rail_customer_ref": m.rail_token.customer_ref if m.rail_token else None,
        "rail_token_ref": m.rail_token.token_ref if m.rail_token else None,
        "rail_display": m.rail_token.display if m.rail_token else None,
        "rail_instrument_kind": (
            "upi_once" if m.rail_token and m.rail_token.instrument_kind == "upi_once" else None
        ),
        "template_id": m.template_id,
    }


def _template_row(t: MandateTemplate) -> dict[str, object]:
    return {
        "tenant_id": t.tenant_id,
        "template_id": t.template_id,
        "name": t.name,
        "currency": t.currency,
        "per_txn_cap_minor": t.per_txn_cap.minor,
        "monthly_cap_minor": t.monthly_cap.minor,
        "allowed_mccs": list(t.allowed_mccs),
        "validity_days": t.validity_days,
        "allowed_agent_ids": list(t.allowed_agent_ids),
        "created_at": t.created_at,
    }


def _template(row: RowMapping) -> MandateTemplate:
    currency = row["currency"]
    return MandateTemplate(
        template_id=row["template_id"],
        tenant_id=row["tenant_id"],
        name=row["name"],
        currency=currency,
        per_txn_cap=Money(minor=row["per_txn_cap_minor"], currency=currency),
        monthly_cap=Money(minor=row["monthly_cap_minor"], currency=currency),
        allowed_mccs=tuple(row["allowed_mccs"]),
        validity_days=row["validity_days"],
        allowed_agent_ids=tuple(row["allowed_agent_ids"]),
        created_at=row["created_at"],
    )


def _mandate(row: RowMapping) -> Mandate:
    currency = row["currency"]
    return Mandate(
        mandate_id=row["mandate_id"],
        tenant_id=row["tenant_id"],
        payer_id=row["payer_id"],
        allowed_agent_ids=tuple(row["allowed_agent_ids"]),
        currency=currency,
        per_txn_cap=Money(minor=row["per_txn_cap_minor"], currency=currency),
        monthly_cap=Money(minor=row["monthly_cap_minor"], currency=currency),
        allowed_mccs=tuple(row["allowed_mccs"]),
        valid_from=row["valid_from"],
        expires_at=row["expires_at"],
        supersedes=row["supersedes"],
        consent_evidence=ConsentEvidence(
            method=row["consent_method"],
            reference=row["consent_reference"],
            captured_at=row["consent_captured_at"],
        ),
        created_at=row["created_at"],
        revoked_by=row["revoked_by"],
        revoked_at=row["revoked_at"],
        template_id=row["template_id"],
        rail_token=None
        if row["rail"] is None
        else RailToken(
            rail=row["rail"],
            customer_ref=row["rail_customer_ref"],
            token_ref=row["rail_token_ref"],
            display=row["rail_display"],
            instrument_kind=row["rail_instrument_kind"] or "card",
        ),
    )


def _refund_row(refund: Refund) -> dict[str, object]:
    row = refund.model_dump(exclude={"amount", "pack"})
    return row | {
        "amount_minor": refund.amount.minor,
        "currency": refund.amount.currency,
        "pack_id": refund.pack.id,
        "pack_version": refund.pack.version,
        "pack_hash": refund.pack.hash,
    }


def _refund(row: RowMapping) -> Refund:
    fields = {k: v for k, v in row.items() if k in Refund.model_fields}
    return Refund.model_validate(
        fields
        | {
            "amount": Money(minor=row["amount_minor"], currency=row["currency"]),
            "pack": PackRef(id=row["pack_id"], version=row["pack_version"], hash=row["pack_hash"]),
        }
    )


def _payment_row(payment: Payment) -> dict[str, object]:
    return {
        "tenant_id": payment.tenant_id,
        "payment_id": payment.payment_id,
        "decision_id": payment.decision_id,
        "mandate_id": payment.mandate_id,
        "amount_minor": payment.amount.minor,
        "currency": payment.amount.currency,
        "rail": payment.rail,
        "status": payment.status,
        "rail_payment_id": payment.rail_payment_id,
        "failure_code": payment.failure_code,
        "debit_after": payment.debit_after,
        "instrument_kind": payment.instrument_kind,
        "approve_by": payment.approve_by,
        "upi_address": payment.upi_address,
        "debit_sent_at": payment.debit_sent_at,
        "late_captured_at": payment.late_captured_at,
        "late_capture_rail_payment_id": payment.late_capture_rail_payment_id,
        "created_at": payment.created_at,
        "updated_at": payment.updated_at,
    }


_conforms_uow: type[UnitOfWork] = PostgresStore  # mypy checks the adapter matches the ports
_conforms_directory: type[TenantDirectory] = PostgresStore
_conforms_bus: type[EventBus] = PostgresStore
_conforms_backlog: type[ConsentBacklog] = PostgresStore
