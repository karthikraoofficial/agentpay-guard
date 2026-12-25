"""The seams between domain code and the outside world (CLAUDE.md non-negotiable 2).

Domain code depends only on these Protocols. Each gets an MVP implementation and a
production implementation later, both in adapters/ (seam table in docs/BUILD-PLAN.md).
Signatures carry the non-negotiables in their types:

- money is `Money` (integer minor units + ISO currency), never a float (8);
- every write-shaped method takes an `IdempotencyKey` (4);
- every tenant-scoped method takes a `TenantId` (3);
- every LLM completion returns its usage and cost (10).

Clock and UnitOfWork were added in Phase 1; UnitOfWork replaced the Phase 0 generic
Store. Later PRDs may refine any of them.
"""

import re
from collections.abc import Callable, Mapping
from collections.abc import Set as AbstractSet
from contextlib import AbstractContextManager
from datetime import date, datetime, timedelta
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, model_validator

from core.domain.audit import SealedAuditRecord, StoredAuditRow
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
from core.domain.idempotency import IdempotencyKey as IdempotencyKey  # re-exported
from core.domain.idempotency import IdempotencyRecord
from core.domain.intents import IntentCheck, IntentId
from core.domain.live_terms import LiveTermsAcceptance
from core.domain.mandate_templates import MandateTemplate
from core.domain.mandates import Mandate, MandateId, MandateTemplateId, RevokedBy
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
from core.domain.parties import TenantId as TenantId  # re-exported for adapters
from core.domain.payments import Payment, PaymentId, RailEvent
from core.domain.rails import RailName, RailToken
from core.domain.refunds import Refund, RefundId, RefundStatus
from core.domain.sandbox import SandboxSeed, TenantProfile
from core.domain.voids import Void
from core.domain.webhooks import TenantEventType, WebhookEndpoint

AttributeValue = str | int | float | bool
Attributes = Mapping[str, AttributeValue]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


# --- Clock ---------------------------------------------------------------------


class Clock(Protocol):
    """The only source of the current time. Read once per request at the API edge and
    passed into the policy engine as a value, never read inside it (ADR-0003)."""

    def now(self) -> datetime:
        """The current instant as an aware UTC datetime."""
        ...


# --- PaymentRail -------------------------------------------------------------

# A debit is never instant on an Indian e-mandate rail (ADR-0013): it is scheduled, then
# captured or failed when the rail settles it.
ChargeStatus = Literal["scheduled", "captured", "failed"]


class RailCharge(_Frozen):
    """The rail's view of the charge for one Payment."""

    payment_id: PaymentId
    status: ChargeStatus
    amount: Money
    rail_payment_id: str | None = None
    failure_code: str | None = None
    # The earliest the rail lets the debit happen, once the Pre-debit notice period ends
    # (ADR-0017). None when there is no such wait, as on the mock rail.
    debit_after: datetime | None = None
    # A debit was attempted but the rail shows no payment for it: one may still appear, so
    # this charge is never taken for one that wasn't debited (#331).
    debit_unknown: bool = False


class RailRefund(_Frozen):
    """The rail's view of one Refund, keyed by our Refund id."""

    refund_id: RefundId
    status: RefundStatus
    amount: Money
    rail_refund_id: str | None = None
    failure_code: str | None = None


class CardRegistration(_Frozen):
    """A Payer registering a card in the rail's own checkout page (#301, ADR-0035)."""

    registration_id: str  # the rail's order
    key_id: str  # the rail's public key id, which its checkout page needs
    customer_ref: str
    # What the rail charges to register the card: its own charge, never one of our Payments.
    amount: Money
    # Set once the Payer has finished: the rail's id for that charge, and the card's token.
    charge_id: str | None = None
    rail_token: RailToken | None = None


class RailOrder(_Frozen):
    """The rail's own order for a Payment, read back from the rail."""

    order_id: str
    status: str
    amount: Money
    notice_status: str | None
    debit_after: datetime | None


# Called just before a debit is sent. It raises to stop it.
BeforeSend = Callable[[], None]


class RailUnavailable(Exception):
    """The rail call's outcome is unknown (timeout, 5xx). The charge may or may not exist, so
    the caller must not guess: it looks the charge up again by Payment id later."""


class DebitNotMade(RailUnavailable):
    """The rail couldn't be asked to debit, so it certainly made none: the request never
    reached it, or it turned it away unread (429). The debit may be sent again."""


class CardCheckout(Protocol):
    """Registers a Payer's card through the rail's checkout page, for the hosted demo's
    real card mode. A lost answer or an error raises `RailUnavailable`."""

    def start(self, tenant_id: TenantId, idempotency_key: IdempotencyKey) -> CardRegistration:
        """Begin a registration. The same Tenant and key find the one already begun."""
        ...

    def find(self, tenant_id: TenantId, registration_id: str) -> CardRegistration | None:
        """The Tenant's registration as it stands, or None if it has none by that id."""
        ...

    def order_for(self, tenant_id: TenantId, payment_id: PaymentId) -> RailOrder | None:
        """The rail's order for the Tenant's Payment, or None if the rail's search doesn't
        list one (yet: a new order takes a while to appear)."""
        ...

    def upi_token(self) -> RailToken:
        """A one-time UPI Rail token for the demo's Payer at the rail (real UPI mode, #304).
        It registers nothing that can be charged: the Payer approves every Payment."""
        ...


class PaymentRail(Protocol):
    """Moves money. Only reached for a payable Decision. Charges are keyed by our Payment id,
    so scheduling the same Payment again never makes a second charge (ADR-0014)."""

    # How long a new charge may take to show up when the rail is asked about its Payment
    # again. A rail that finds charges through a search index can miss one made moments
    # ago and make a second, so nothing asks it about a Payment younger than this.
    lookup_lag: timedelta

    def schedule_charge(
        self,
        tenant_id: TenantId,
        rail_token: RailToken,
        amount: Money,
        payment_id: PaymentId,
        idempotency_key: IdempotencyKey,
    ) -> RailCharge:
        """Schedule the debit. A final refusal comes back as `failed`; an unknown outcome
        raises `RailUnavailable`. A rail with a Pre-debit notice period answers
        `scheduled` with `debit_after`, and `debit` makes the debit later."""
        ...

    def debit(
        self,
        tenant_id: TenantId,
        rail_token: RailToken,
        amount: Money,
        payment_id: PaymentId,
        idempotency_key: IdempotencyKey,
        before_send: BeforeSend,
    ) -> RailCharge | None:
        """Debit the card for a scheduled charge once its notice period is over. Never
        debits twice for one Payment asked one after another: once a debit was made, this
        returns its charge. A rail without idempotency keys (Razorpay) ignores the key and
        checks the Payment's own charge instead (ADR-0014).
        `scheduled` with no rail payment id means not yet. None: the rail has no charge
        for the Payment.

        `before_send` is called once, just before the call that can move money and after
        every lookup; if it raises, nothing is sent (#331). After it, an answer with no
        rail payment id, or `DebitNotMade`, says no debit was made. Any other error,
        `RailUnavailable` included, leaves that unknown."""
        ...

    def collect(
        self,
        tenant_id: TenantId,
        rail_token: RailToken,
        amount: Money,
        payment_id: PaymentId,
        upi_address: str,
        expires_in_minutes: int,
        idempotency_key: IdempotencyKey,
    ) -> RailCharge:
        """One-time UPI (ADR-0034): ask the Payer at `upi_address` to approve the Payment.
        The address is used for this request only and never kept. Keyed by Payment id, so
        asking again never makes a second charge. The rail stops waiting for the Payer
        after `expires_in_minutes`, so an approval can't outlive the Payment window. A
        refusal, or a decline the rail knows at once, comes back as `failed`; an
        approval as `scheduled` with a rail payment id, settled later as a card debit is;
        an unknown outcome raises `RailUnavailable`."""
        ...

    def get_charge(self, tenant_id: TenantId, payment_id: PaymentId) -> RailCharge | None:
        """The charge for a Payment as the rail sees it now, or None if there is none."""
        ...

    def refund(
        self,
        tenant_id: TenantId,
        payment_id: PaymentId,
        rail_payment_id: str | None,
        refund_id: RefundId,
        amount: Money,
        idempotency_key: IdempotencyKey,
    ) -> RailRefund:
        """Return `amount` of a Payment's charge, which the rail knows as
        `rail_payment_id`. The rail goes by that id, never by a search that may not list a
        new charge yet (#333); None means no debit was made, so there is nothing to
        return. Keyed by our Refund id, so asking again for
        the same Refund never refunds twice. A refusal comes back as `failed`; an unknown
        outcome raises `RailUnavailable`."""
        ...

    def get_refund(
        self,
        tenant_id: TenantId,
        payment_id: PaymentId,
        rail_payment_id: str | None,
        refund_id: RefundId,
    ) -> RailRefund | None:
        """A Refund of a Payment as the rail sees it now, or None if the rail has none by
        that id."""
        ...


# --- ModelGateway ------------------------------------------------------------


class Completion(_Frozen):
    """A model reply plus the usage that non-negotiable 10 requires on every call.
    `stop_reason` is passed through (e.g. "end_turn", "max_tokens", "refusal"), so a
    caller can treat anything but a clean finish as unusable."""

    text: str
    stop_reason: str
    model: str
    prompt_version: str
    tokens_in: int
    tokens_out: int
    cost_usd_micros: int
    latency_ms: int


Effort = Literal["low", "medium", "high", "xhigh", "max"]


class ModelGatewayError(Exception):
    """A model call produced no reply. Callers fail closed (non-negotiable 1)."""


class ModelTimeout(ModelGatewayError):
    """No reply within `timeout_ms`."""


class ModelUnavailable(ModelGatewayError):
    """The provider refused or failed the call: a network, auth, rate-limit or server
    error."""


class ModelSpendCapReached(ModelUnavailable):
    """The Tenant's Model spend cap for this purpose is used up today, so the model was
    not called (ADR-0020). A ModelUnavailable, so every caller already fails closed."""


class ModelCallCounter(Protocol):
    """Counts model calls per Tenant, purpose and UTC day for the Model spend cap. Each
    count commits on its own, outside any Tenant transaction: a call costs money even if
    the work around it rolls back (ADR-0020)."""

    def take_model_call(self, tenant_id: TenantId, purpose: str, day: date, limit: int) -> bool:
        """Count one call if fewer than `limit` are counted for that day; True if it was."""
        ...


class ModelGateway(Protocol):
    """The only route to an LLM. Never called from core/policy (non-negotiable 1).
    Returns a `Completion`, or raises `ModelTimeout` or `ModelUnavailable`. `effort`
    is passed to the model when given; None leaves the model's default."""

    def complete(
        self,
        tenant_id: TenantId,
        purpose: str,
        model: str,
        prompt_version: str,
        system: str,
        user: str,
        max_tokens: int,
        timeout_ms: int,
        effort: Effort | None = None,
    ) -> Completion: ...


# --- UnitOfWork ----------------------------------------------------------------


# Events the outbox carries: a step_up's Consent request and a new Dispute, each for its
# workflow; a Regenerate or close of a Dispute, to nudge its workflow; and the Tenant
# webhook events, for the Tenant's endpoint.
EventType = (
    Literal["consent_requested", "dispute_opened", "dispute_regenerate", "dispute_closed"]
    | TenantEventType
)

# What the API tells a waiting `dispute_pack` workflow: build the next pack version, or
# stop waiting because the Dispute was signed off or withdrawn.
DisputeSignal = Literal["regenerate", "closed"]


class DecisionHistory(_Frozen):
    """The answers of `TenantTransaction.decision_history`."""

    spent_minor: int
    velocity_count: int | None
    merchant_paid: bool | None


class DomainEvent(_Frozen):
    event_id: str
    tenant_id: TenantId
    event_type: EventType
    occurred_at: datetime
    # Identifiers, statuses, codes, amounts in minor units and timestamps only: never
    # personal data, Rail token refs or free text.
    payload: Mapping[str, str | int | None]
    # Failed sends so far; only Tenant webhook events are retried with backoff.
    attempts: int = 0


class TenantTransaction(Protocol):
    """One atomic piece of work for one Tenant. Every read and write made through it is
    scoped by its tenant_id (non-negotiable 3). Typed operations, such as locking a
    Mandate or appending an Audit record, are added here as features need them."""

    @property
    def tenant_id(self) -> TenantId: ...

    def add_payer(self, payer: Payer) -> None: ...

    def get_payer(self, payer_id: PayerId) -> Payer | None: ...

    def find_payer_by_external_ref(self, external_ref: str) -> Payer | None: ...

    def add_agent(self, agent: Agent) -> None: ...

    def get_agent(self, agent_id: AgentId) -> Agent | None: ...

    def find_agent_by_external_ref(self, external_ref: str) -> Agent | None: ...

    def list_agents(self) -> list[Agent]:
        """All the Tenant's Agents, oldest first (#387)."""
        ...

    def integration_progress(self) -> IntegrationProgress:
        """The earliest Decision, Payment, webhook endpoint and Tenant webhook delivery the
        Tenant has, for the Console's checklist (#387). Read from the records themselves."""
        ...

    def set_agent_status(self, agent_id: AgentId, status: AgentStatus) -> Agent | None:
        """Change an Agent's status; None if the Agent isn't in this Tenant."""
        ...

    def add_mandate(self, mandate: Mandate) -> None: ...

    def get_mandate(self, mandate_id: MandateId) -> Mandate | None: ...

    def revoke_mandate(self, mandate_id: MandateId, revoked_by: RevokedBy, at: datetime) -> bool:
        """Revoke an unrevoked Mandate. False if it was already revoked or doesn't exist,
        so two racing revocations can't both succeed."""
        ...

    def list_mandates(
        self, payer_id: PayerId, limit: int, before: tuple[datetime, MandateId] | None
    ) -> list[Mandate]:
        """A Payer's Mandates, newest first by (created_at, mandate_id), strictly older
        than `before` when given."""
        ...

    def add_mandate_template(self, template: MandateTemplate) -> bool:
        """Store a template. False if the Tenant already has one of that name."""
        ...

    def get_mandate_template(self, template_id: MandateTemplateId) -> MandateTemplate | None: ...

    def find_mandate_template(self, name: str) -> MandateTemplate | None: ...

    def list_mandate_templates(self) -> list[MandateTemplate]:
        """All the Tenant's templates, oldest first."""
        ...

    def fitting_mandates(
        self, payer_ref: str, agent_id: AgentId, currency: str, now: datetime, limit: int
    ) -> list[Mandate]:
        """The active Mandates (not revoked, valid at `now`) of the Payer with this external
        ref that list this Agent, in this currency: at most `limit`, oldest first. One
        statement. Empty when the ref names no Payer (#376)."""
        ...

    def lock_mandate(self, mandate_id: MandateId) -> Mandate | None:
        """Read a Mandate and hold it until this transaction ends, so Decisions on one
        Mandate run one after another. Always taken before the chain head."""
        ...

    def add_decision(self, decision: Decision) -> None: ...

    def allowed_spend(self, mandate_id: MandateId, start: datetime, end: datetime) -> int:
        """Spent this month: the minor units of allowed Decisions on a Mandate decided in
        [start, end), plus approved step_ups resolved in [start, end), leaving out any
        that were Voided."""
        ...

    def decision_history(
        self,
        mandate_id: MandateId,
        month: tuple[datetime, datetime],
        velocity: tuple[datetime, datetime] | None,
        merchant: tuple[PayerId, str] | None,
    ) -> DecisionHistory:
        """What a Decision reads about past Decisions, in one round trip: the spend over
        `month` ([start, end), as `allowed_spend`); when `velocity` is given, the Decisions
        on the Mandate of any Outcome decided in (after, until], with `until` inclusive so
        earlier Decisions at the same instant count (Velocity); and when `merchant` is
        given as (Payer, merchant id), whether any of the Payer's Mandates has an allowed
        Decision for that merchant that wasn't Voided (the New merchant Signal; read
        without a lock, a race only adds a step_up). Parts not asked for come back None."""
        ...

    def add_payment(self, payment: Payment) -> None:
        """Store a new Payment. A second Payment for the same Decision is refused, so a
        Decision can never be paid twice (ADR-0014)."""
        ...

    def get_payment(self, payment_id: PaymentId) -> Payment | None: ...

    def get_payment_for_decision(self, decision_id: DecisionId) -> Payment | None: ...

    def lock_payment(self, payment_id: PaymentId) -> Payment | None:
        """Read a Payment and hold it until this transaction ends, so two reports from
        the rail about one Payment apply one after another."""
        ...

    def add_rail_event(self, event: RailEvent) -> None:
        """Keep a rail event we acted on. An event id is kept at most once."""
        ...

    def get_rail_event(self, event_id: str) -> RailEvent | None: ...

    def add_void(self, void: Void) -> None:
        """Store a Void for lookup. A Decision is Voided at most once."""
        ...

    def get_void(self, decision_id: DecisionId) -> Void | None: ...

    def add_demo_control(self, control: DemoControl) -> None:
        """Store a Demo control for lookup beside its Audit record (ADR-0032)."""
        ...

    def get_demo_control(self, kind: DemoControlKind, target_id: str) -> DemoControl | None:
        """The earliest Demo control of `kind` on `target_id`, if any. Callers read it only
        for the configured Demo Tenant (core.demo_controls.control_for)."""
        ...

    def latest_demo_control(self, kind: DemoControlKind, target_id: str) -> DemoControl | None:
        """The newest Demo control of `kind` on `target_id`, if any: a rail outage can run
        again after its cooldown (ADR-0032)."""
        ...

    def update_payment(self, payment: Payment) -> None:
        """Store a Payment's new status (see Payment.charged)."""
        ...

    def add_refund(self, refund: Refund) -> None:
        """Store a new Refund."""
        ...

    def lock_refund(self, refund_id: RefundId) -> Refund | None:
        """Read a Refund and hold it until this transaction ends, so two answers from the
        rail about one Refund apply one after another."""
        ...

    def update_refund(self, refund: Refund) -> None:
        """Store a Refund's new status (see Refund.settled)."""
        ...

    def list_refunds(self, payment_id: PaymentId) -> list[Refund]:
        """A Payment's Refunds, oldest first."""
        ...

    def add_consent_request(self, consent: ConsentRequest) -> None: ...

    def add_intent_check(self, check: IntentCheck) -> None: ...

    def get_intent_check(self, intent_id: IntentId) -> IntentCheck | None: ...

    def get_consent_request(self, decision_id: DecisionId) -> ConsentRequest | None:
        """A Decision's Consent request, with its resolution if any. The same holds for
        every Consent request read below."""
        ...

    def find_consent_request(
        self, consent_request_id: ConsentRequestId
    ) -> ConsentRequest | None: ...

    def list_consent_requests(
        self,
        status: ConsentStatus | None,
        now: datetime,
        limit: int,
        before: tuple[datetime, ConsentRequestId] | None,
    ) -> list[ConsentRequest]:
        """Consent requests newest first by (created_at, consent_request_id), strictly
        older than `before` when given. `status` is judged against `now`."""
        ...

    def lock_consent_request(self, consent_request_id: ConsentRequestId) -> ConsentRequest | None:
        """Read a Consent request, with its resolution if any, and hold it until this
        transaction ends, so two resolutions can't race. Taken before the chain head."""
        ...

    def add_consent_resolution(self, resolution: ConsentResolution) -> None:
        """Record how a Consent request ended. A request has at most one resolution."""
        ...

    def publish(self, event: DomainEvent) -> None:
        """Write an event to the outbox in this transaction (the transactional outbox)."""
        ...

    def add_consent_link(self, link: ConsentLink) -> None:
        """Store a new link and revoke every earlier one for the same Consent request, so
        at most one works."""
        ...

    def get_consent_link(self, token_hash: str) -> ConsentLink | None: ...

    def get_decision(self, decision_id: DecisionId) -> Decision | None: ...

    def list_related_decisions(
        self, mandate_id: MandateId, agent_id: AgentId, merchant_id: str
    ) -> list[Decision]:
        """Every Decision on a Mandate by one Agent at one merchant, oldest first."""
        ...

    def list_payer_decisions(self, payer_id: PayerId, merchant_id: str) -> list[Decision]:
        """Every Decision at one merchant under any of the Payer's Mandates, oldest
        first."""
        ...

    def add_dispute(self, dispute: Dispute) -> None:
        """Store a new Dispute. A second Dispute for the same Payment is refused."""
        ...

    def get_dispute(self, dispute_id: DisputeId) -> Dispute | None: ...

    def get_dispute_for_payment(self, payment_id: PaymentId) -> Dispute | None: ...

    def lock_dispute(self, dispute_id: DisputeId) -> Dispute | None:
        """Read a Dispute and hold it until this transaction ends, so two builds of its
        Evidence pack apply one after another."""
        ...

    def update_dispute(self, dispute: Dispute) -> None:
        """Store a Dispute's new status."""
        ...

    def add_evidence_pack(self, pack: EvidencePack) -> None:
        """Store a pack version. A version is written once and never changed."""
        ...

    def add_review_link(self, link: ReviewLink) -> None:
        """Store a new Review link and revoke every earlier one for the same Dispute, so
        at most one works."""
        ...

    def get_review_link(self, token_hash: str) -> ReviewLink | None: ...

    def use_review_link(self, token_hash: str, at: datetime) -> None:
        """Mark a Review link used: Sign-off through it uses it up."""
        ...

    def evidence_pack_bodies(self, dispute_id: DisputeId) -> list[tuple[int, bytes]]:
        """Every stored version of a Dispute's pack as its exact stored bytes, oldest
        first, for checking: read raw, so an altered pack is reported, not refused."""
        ...

    def get_evidence_pack(self, dispute_id: DisputeId) -> EvidencePack | None:
        """A Dispute's latest pack version, if one has been built."""
        ...

    def audit_records_for(
        self, decision_ids: AbstractSet[DecisionId], up_to_seq: int
    ) -> list[SealedAuditRecord]:
        """The Audit records of these Decisions with seq at most `up_to_seq`, in seq
        order."""
        ...

    def list_rail_events(self, payment_id: PaymentId) -> list[RailEvent]:
        """The rail events kept for a Payment, oldest first."""
        ...

    def get_webhook_endpoint(self) -> WebhookEndpoint | None:
        """The Tenant's webhook endpoint, if it registered one."""
        ...

    def save_webhook_endpoint(self, endpoint: WebhookEndpoint) -> None:
        """Register the Tenant's endpoint, or replace it: a Tenant has at most one."""
        ...

    def count_decision_request(self, window: int) -> int:
        """Count one Decision request in this Tenant's minute `window` (core.decision_rate)
        and return how many the window holds now, this one included. Committed on its own,
        before the Decision's transaction, so a refused request leaves no other trace. A new
        window drops counters from long ago."""
        ...

    def lock_chain_head(self) -> tuple[int, str]:
        """The Tenant's last Audit record (seq, record_hash), held until this transaction
        ends; (0, ZERO_HASH) before the first record."""
        ...

    def append_audit_record(self, sealed: SealedAuditRecord) -> None:
        """Add the next record and move the chain head. Records are never changed."""
        ...

    def get_audit_record(self, audit_record_id: AuditRecordId) -> SealedAuditRecord | None: ...

    def read_audit_chain(self) -> tuple[list[StoredAuditRow], tuple[int, str]]:
        """Every stored Audit record in seq order, and the chain head, without locking."""
        ...

    def claim_idempotency_key(self, key: IdempotencyKey) -> bool:
        """Hold `key` until this transaction ends. False, without waiting, if another
        transaction holds it: that call is still in flight."""
        ...

    def get_idempotency_record(self, key: IdempotencyKey) -> IdempotencyRecord | None: ...

    def save_idempotency_record(self, record: IdempotencyRecord) -> None:
        """Store a response, replacing an expired record with the same key."""
        ...


class UnitOfWork(Protocol):
    """Opens tenant-scoped transactions. Work done in one commits together when the block
    exits cleanly and is discarded if it raises, so a Decision, its Audit record and its
    idempotency entry are stored together or not at all (ADR-0004)."""

    def transaction(self, tenant_id: TenantId) -> AbstractContextManager[TenantTransaction]: ...


class ConsoleDirectory(Protocol):
    """Console users, sign-in links and sessions (#384). Like API keys and Consent links these
    are looked up before a Tenant is known, so none of it is tenant-scoped; every row still
    carries its tenant_id. Tokens are stored as hashes only."""

    def add_console_user(self, user: ConsoleUser) -> bool:
        """False if there is no such Tenant, or the email already belongs to a user."""
        ...

    def console_user_by_email(self, email: str) -> ConsoleUser | None: ...

    def add_sign_in_link(self, link: SignInLink) -> None:
        """Store a link, revoking the user's earlier unused ones."""
        ...

    def redeem_sign_in_link(self, token_hash: str, now: datetime) -> ConsoleUser | None:
        """Use a link: its user if it is unused, unrevoked and unexpired, and mark it used in
        the same step, so two requests can't both redeem it. None otherwise."""
        ...

    def add_console_session(self, session: ConsoleSession) -> None: ...

    def console_session(self, token_hash: str, now: datetime) -> ConsoleSessionGrant | None:
        """The live session a token hash names: not ended, not expired."""
        ...

    def end_console_session(self, token_hash: str, now: datetime) -> bool: ...

    def accept_live_terms(self, acceptance: LiveTermsAcceptance) -> LiveTermsAcceptance:
        """Record an acceptance of the live terms (#388). The first acceptance of a version
        by the Tenant stands: accepting it again returns that one and changes nothing."""
        ...

    def live_terms_acceptance(
        self, tenant_id: TenantId, version: str
    ) -> LiveTermsAcceptance | None: ...


class SandboxDirectory(Protocol):
    """Sandbox Tenants from self-serve signup (#386, ADR-0045), and whether a Tenant is one."""

    def create_sandbox(self, seed: SandboxSeed) -> bool:
        """Write the whole seed (Tenant, owner, Payer, Agent, template, Mandate) in one
        transaction. False if the owner's email already belongs to a Console user, and then
        nothing is written."""
        ...

    def sandboxes_created_since(self, since: datetime) -> int: ...

    def tenant_profile(self, tenant_id: TenantId) -> TenantProfile | None:
        """Whether the Tenant is a sandbox and whether it is disabled. None if no such Tenant."""
        ...

    def claim_sandbox_keys(self, tenant_id: TenantId, at: datetime) -> bool:
        """Record that a sandbox's first keys are being issued: True only the first time, for
        a sandbox that isn't disabled, so its first keys are shown once."""
        ...

    def idle_sandboxes(self, since: datetime) -> list[TenantId]:
        """Sandboxes not yet disabled, made before `since`, with no Audit record since then."""
        ...

    def disable_tenant(self, tenant_id: TenantId, at: datetime) -> int:
        """Mark the Tenant disabled and revoke every key it holds, at once. Returns how many
        keys were revoked; disabling again revokes none. Nothing is deleted."""
        ...


class TenantDirectory(Protocol):
    """Tenants, their API keys and Consent links. The only lookups that aren't
    tenant-scoped, because they are how a request's Tenant is found. Keys and link tokens
    are stored as hashes only."""

    def create_tenant(self, tenant_id: TenantId, name: str, created_at: datetime) -> None: ...

    def add_api_key(
        self,
        tenant_id: TenantId,
        key_prefix: str,
        key_hash: str,
        scopes: AbstractSet[ApiKeyScope],
        created_at: datetime,
        agent_id: AgentId | None = None,
    ) -> bool:
        """Store a key's hash with its scopes, bound to `agent_id` if given. False if there
        is no such Tenant, or the Agent isn't one of its own."""
        ...

    def api_key(self, key_hash: str) -> ApiKeyGrant | None:
        """The grant for a key, or None if it is unknown or revoked."""
        ...

    def revoke_api_key(
        self, tenant_id: TenantId, key_prefix: str, at: datetime
    ) -> ApiKeyDetails | Literal["not_found", "ambiguous"]:
        """Revoke the Tenant's key with this prefix, from `at`. Revoking again changes
        nothing and returns the same details. Never reaches another Tenant's key."""
        ...

    def api_key_details(self, tenant_id: TenantId, key_hash: str) -> ApiKeyDetails | None:
        """A key's non-secret details, read within its own Tenant (key introspection)."""
        ...

    def list_api_keys(self, tenant_id: TenantId) -> list[ApiKeyDetails]:
        """Every key the Tenant holds, revoked ones too, oldest first: never a secret or a
        hash (#387)."""
        ...

    def consent_link(self, token_hash: str) -> ConsentLink | None:
        """The link a token hash names, from any Tenant: like an API key, a link is how a
        public request's Tenant is found."""
        ...

    def review_link(self, token_hash: str) -> ReviewLink | None:
        """The Review link a token hash names, from any Tenant, as with a Consent link."""
        ...

    def scheduled_payments(
        self, created_before: datetime, now: datetime, rail: RailName | None = None
    ) -> list[tuple[TenantId, PaymentId]]:
        """Payments still scheduled that were made before `created_before` and are not in
        a Pre-debit notice period at `now`, in every Tenant, oldest first: what the
        reconciliation sweep asks the rail about. Only those on `rail`, if given. Never a
        one-time UPI Payment still waiting for the Payer: nothing has reached the rail. One
        sent to the rail counts from the Payer's collect, not from when it was made."""
        ...

    def late_captures(
        self, since: datetime, rail: RailName | None = None
    ) -> list[tuple[TenantId, PaymentId]]:
        """Failed Payments the rail reported a capture for at or after `since`, in every
        Tenant, earliest first: the Late captures an operator is alerted on (#344). Only
        those on `rail`, if given."""
        ...

    def unapproved_payments(self, now: datetime) -> list[tuple[TenantId, PaymentId]]:
        """One-time UPI Payments still waiting for the Payer whose Payment window ended
        by `now`, in every Tenant, earliest first: what the window-end step fails."""
        ...

    def pending_refunds(
        self, created_before: datetime, rail: RailName | None = None
    ) -> list[tuple[TenantId, PaymentId, RefundId]]:
        """Refunds still pending that were asked for before `created_before`, in every
        Tenant, oldest first: what the reconciliation sweep asks the rail about (#209).
        Only those of Payments on `rail`, if given."""
        ...

    def due_debits(
        self, now: datetime, rail: RailName | None = None
    ) -> list[tuple[TenantId, PaymentId]]:
        """Payments whose notice period ended by `now` and whose card has not been
        debited yet, in every Tenant, earliest first: what the debit step debits. Only
        those on `rail`, if given."""
        ...

    def notice_ended_by_control(self, tenant_id: TenantId) -> list[PaymentId]:
        """This Tenant's Payments not debited yet whose notice period a Demo control ended
        (`expire_notice` or `settle_now`, ADR-0032). The debit step asks only for the
        configured Demo Tenant."""
        ...

    def settled_now_by_control(self, tenant_id: TenantId) -> list[PaymentId]:
        """This Tenant's debited Payments, still scheduled, that a `settle_now` Demo control
        names (#287): the sweep settles them without waiting out Mock settle's delay. It
        asks only for the configured Demo Tenant."""
        ...

    def payment_tenant(self, payment_id: PaymentId) -> TenantId | None:
        """The Tenant whose Payment this is: how a rail webhook's Tenant is found. One rail
        account serves every Tenant (ADR-0012), so events are matched by our own ids."""
        ...


# --- EventBus ------------------------------------------------------------------


class EventBus(Protocol):
    """The relay's side of the outbox. MVP: a Postgres table; production: a managed queue
    with the same contract. Events are written with `TenantTransaction.publish`, so they
    commit or roll back with the work that raised them.

    `undelivered` is the one read here not scoped to a Tenant, like TenantDirectory's key
    lookup, because the relay finds work for every Tenant. Every write is scoped."""

    def undelivered(
        self,
        limit: int,
        now: datetime | None = None,
        event_types: AbstractSet[str] | None = None,
    ) -> list[DomainEvent]:
        """Events not yet delivered nor given up, oldest first. With `now`, only those
        due by then: an event put off by `retry_later` waits until its time. With
        `event_types`, only events of those types."""
        ...

    def mark_delivered(self, tenant_id: TenantId, event_id: str, at: datetime) -> None: ...

    def retry_later(self, tenant_id: TenantId, event_id: str, at: datetime) -> None:
        """Count a failed send and put the event off until `at`."""
        ...

    def give_up(self, tenant_id: TenantId, event_id: str, at: datetime) -> None:
        """Stop trying to deliver the event."""
        ...


class ConsentBacklog(Protocol):
    """A read across every Tenant for the stuck-consent alert (#228), like EventBus's
    `undelivered`: it returns a count only, never a Tenant's records."""

    def expired_unresolved_consents(self, expired_before: datetime) -> int:
        """Consent requests that expired before `expired_before` and have no resolution,
        not even `expired`: their workflow never wrote one."""
        ...


# --- Tenant webhooks ----------------------------------------------------------


class SecretBox(Protocol):
    """Encrypts a secret we must use again later, such as a Tenant webhook signing
    secret, with a key from settings (ADR-0015)."""

    def encrypt(self, secret: str) -> str: ...

    def decrypt(self, ciphertext: str) -> str: ...


class WebhookUnreachable(Exception):
    """The endpoint couldn't be reached: a timeout, refused connection or bad TLS."""


class EmailNotSent(Exception):
    """A message wasn't sent: the server refused it, couldn't be reached, or none is set.
    The text never holds the recipient, the body or a credential."""


class EmailMessage(_Frozen):
    """One plain-text email. A recipient or subject with a line break could add headers
    (and so recipients), so it is refused when the message is built."""

    to: str
    subject: str
    body: str

    @model_validator(mode="after")
    def _safe_headers(self) -> "EmailMessage":
        for value in (self.to, self.subject):
            if "\r" in value or "\n" in value:
                raise ValueError("an email header can't hold a line break")
        if not re.fullmatch(r"[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+", self.to):
            raise ValueError("an email needs exactly one recipient address")
        return self


class EmailSender(Protocol):
    """Sends one email. Raises `EmailNotSent` if it can't, and never logs the message or
    any credential."""

    def send(self, message: EmailMessage) -> None: ...


class WebhookSender(Protocol):
    """Posts a Tenant webhook. Returns the HTTP status, or raises `WebhookUnreachable`.
    Never logs the body or headers."""

    def post(self, url: str, body: bytes, headers: Mapping[str, str]) -> int: ...


# --- Workflow ------------------------------------------------------------------


class Workflow(Protocol):
    """Durable consent and Dispute workflows (ADR-0009). MVP and production: Temporal.

    The workflow ID is the Consent request ID, so starting one twice does nothing.
    Postgres owns consent state; the workflow only waits, notifies and writes the expiry
    record, so a signal is a best-effort nudge to stop waiting."""

    def start_consent(
        self, tenant_id: TenantId, consent_request_id: ConsentRequestId, expires_at: datetime
    ) -> None: ...

    def signal_resolved(
        self, tenant_id: TenantId, consent_request_id: ConsentRequestId
    ) -> None: ...

    def start_dispute_pack(
        self, tenant_id: TenantId, dispute_id: DisputeId, respond_by: datetime
    ) -> None:
        """Start the workflow that builds a Dispute's Evidence pack and expires the Dispute
        at `respond_by`. Its ID is the Dispute ID, so starting it twice does nothing."""
        ...

    def signal_dispute(
        self, tenant_id: TenantId, dispute_id: DisputeId, signal: DisputeSignal
    ) -> None:
        """Nudge the Dispute's workflow. Postgres owns Dispute state, so a workflow that
        has already finished needs nothing and the call does nothing."""
        ...


# --- Telemetry -----------------------------------------------------------------


class Span(Protocol):
    def set_attribute(self, key: str, value: AttributeValue) -> None: ...


class Telemetry(Protocol):
    """Traces and metrics without importing a vendor SDK into core/. Metric attributes are
    identifiers and codes only, never names, amounts or free text."""

    def start_span(self, name: str, attributes: Attributes) -> AbstractContextManager[Span]: ...

    def record_metric(self, name: str, value: float, attributes: Attributes) -> None:
        """A measurement into a histogram, such as a duration in milliseconds."""
        ...

    def count(self, name: str, attributes: Attributes, value: int = 1) -> None:
        """Add to a counter, such as one more Intent check with a verdict."""
        ...

    def set_gauge(self, name: str, value: float, attributes: Attributes) -> None:
        """The current value of something, such as Payments unsettled now. It is exported
        as is until set again."""
        ...
