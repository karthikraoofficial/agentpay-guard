"""Table definitions shared by the Postgres store and Alembic. Every table has
tenant_id (non-negotiable 3); tenant-owned tables key on (tenant_id, id)."""

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Table,
    UniqueConstraint,
    false,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

metadata = MetaData()

tenants = Table(
    "tenants",
    metadata,
    Column("tenant_id", String, primary_key=True),
    Column("name", String, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    # Self-serve signup (#386): a sandbox pays only on the mock rail; a disabled Tenant's
    # keys are all revoked; a sandbox's first keys are shown once, at its first sign-in.
    Column("sandbox", Boolean, nullable=False, server_default=false()),
    Column("disabled_at", DateTime(timezone=True), nullable=True),
    Column("sandbox_keys_issued_at", DateTime(timezone=True), nullable=True),
    Index("tenants_sandbox_created", "created_at", postgresql_where=text("sandbox")),
)

api_keys = Table(
    "api_keys",
    metadata,
    Column("key_hash", String, primary_key=True),
    Column("tenant_id", String, ForeignKey("tenants.tenant_id"), nullable=False, index=True),
    Column("key_prefix", String, nullable=False),
    Column("scopes", ARRAY(String), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    # A key bound to one Agent (#375), and when it was revoked, if it was.
    Column("agent_id", String, nullable=True),
    Column("revoked_at", DateTime(timezone=True), nullable=True),
    ForeignKeyConstraint(["tenant_id", "agent_id"], ["agents.tenant_id", "agents.agent_id"]),
)

payers = Table(
    "payers",
    metadata,
    Column("tenant_id", String, ForeignKey("tenants.tenant_id"), primary_key=True),
    Column("payer_id", String, primary_key=True),
    Column("display_name", String, nullable=False),
    Column("contact_ref", String, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("external_ref", String, nullable=True),
    Index(
        "payers_external_ref_unique",
        "tenant_id",
        "external_ref",
        unique=True,
        postgresql_where=text("external_ref IS NOT NULL"),
    ),
)

agents = Table(
    "agents",
    metadata,
    Column("tenant_id", String, ForeignKey("tenants.tenant_id"), primary_key=True),
    Column("agent_id", String, primary_key=True),
    Column("name", String, nullable=False),
    Column("status", String, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("external_ref", String, nullable=True),
    CheckConstraint("status IN ('active', 'disabled')", name="agents_status_valid"),
    Index(
        "agents_external_ref_unique",
        "tenant_id",
        "external_ref",
        unique=True,
        postgresql_where=text("external_ref IS NOT NULL"),
    ),
)

idempotency_keys = Table(
    "idempotency_keys",
    metadata,
    Column("tenant_id", String, ForeignKey("tenants.tenant_id"), primary_key=True),
    Column("key", String, primary_key=True),
    Column("request_hash", String, nullable=False),
    Column("status_code", Integer, nullable=False),
    Column("body", LargeBinary, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)

console_users = Table(
    "console_users",
    metadata,
    Column("tenant_id", String, ForeignKey("tenants.tenant_id"), primary_key=True),
    Column("user_id", String, primary_key=True),
    Column("email", String, nullable=False, unique=True),
    Column("role", String, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    CheckConstraint("role IN ('owner', 'member')", name="console_users_role_valid"),
)

console_sign_in_links = Table(
    "console_sign_in_links",
    metadata,
    Column("token_hash", String, primary_key=True),
    Column("tenant_id", String, nullable=False),
    Column("user_id", String, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("used_at", DateTime(timezone=True), nullable=True),
    Column("revoked_at", DateTime(timezone=True), nullable=True),
    ForeignKeyConstraint(
        ["tenant_id", "user_id"], ["console_users.tenant_id", "console_users.user_id"]
    ),
    Index("ix_console_sign_in_links_user", "tenant_id", "user_id"),
)

console_sessions = Table(
    "console_sessions",
    metadata,
    Column("token_hash", String, primary_key=True),
    Column("tenant_id", String, nullable=False),
    Column("user_id", String, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("ended_at", DateTime(timezone=True), nullable=True),
    ForeignKeyConstraint(
        ["tenant_id", "user_id"], ["console_users.tenant_id", "console_users.user_id"]
    ),
)

# Who accepted which version of the live terms, and when (#388, ADR-0046). The first
# acceptance of a version stands; rows are only ever added.
live_terms_acceptances = Table(
    "live_terms_acceptances",
    metadata,
    Column("tenant_id", String, ForeignKey("tenants.tenant_id"), primary_key=True),
    Column("version", String, primary_key=True),
    Column("terms_hash", String, nullable=False),
    Column("user_id", String, nullable=False),
    Column("accepted_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(
        ["tenant_id", "user_id"], ["console_users.tenant_id", "console_users.user_id"]
    ),
)

mandate_templates = Table(
    "mandate_templates",
    metadata,
    Column("tenant_id", String, ForeignKey("tenants.tenant_id"), primary_key=True),
    Column("template_id", String, primary_key=True),
    Column("name", String, nullable=False),
    Column("currency", String(3), nullable=False),
    Column("per_txn_cap_minor", BigInteger, nullable=False),
    Column("monthly_cap_minor", BigInteger, nullable=False),
    Column("allowed_mccs", ARRAY(String), nullable=False),
    Column("validity_days", Integer, nullable=False),
    Column("allowed_agent_ids", ARRAY(String), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("tenant_id", "name", name="mandate_templates_name_unique"),
)

mandates = Table(
    "mandates",
    metadata,
    Column("tenant_id", String, ForeignKey("tenants.tenant_id"), primary_key=True),
    Column("mandate_id", String, primary_key=True),
    Column("payer_id", String, nullable=False),
    Column("allowed_agent_ids", ARRAY(String), nullable=False),
    Column("currency", String(3), nullable=False),
    Column("per_txn_cap_minor", BigInteger, nullable=False),
    Column("monthly_cap_minor", BigInteger, nullable=False),
    Column("allowed_mccs", ARRAY(String), nullable=False),
    Column("valid_from", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("supersedes", String, nullable=True),
    Column("consent_method", String, nullable=False),
    Column("consent_reference", String, nullable=False),
    Column("consent_captured_at", DateTime(timezone=True), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("revoked_by", String, nullable=True),
    Column("revoked_at", DateTime(timezone=True), nullable=True),
    Column("rail", String, nullable=True),
    Column("rail_customer_ref", String, nullable=True),
    Column("rail_token_ref", String, nullable=True),
    Column("rail_display", String, nullable=True),
    # The Rail token's Instrument kind (#302); NULL on a card, as on every older Mandate.
    Column("rail_instrument_kind", String, nullable=True),
    # The Mandate template these terms came from (#382); the terms above are complete anyway.
    Column("template_id", String, nullable=True),
    ForeignKeyConstraint(["tenant_id", "payer_id"], ["payers.tenant_id", "payers.payer_id"]),
    ForeignKeyConstraint(
        ["tenant_id", "template_id"],
        ["mandate_templates.tenant_id", "mandate_templates.template_id"],
    ),
    CheckConstraint("rail_instrument_kind = 'upi_once'", name="mandates_rail_instrument_kind"),
    CheckConstraint(
        "(rail IS NULL) = (rail_customer_ref IS NULL) AND (rail IS NULL) = (rail_token_ref IS NULL)"
        " AND (rail IS NULL) = (rail_display IS NULL) AND rail IN ('razorpay', 'mock')",
        name="mandates_rail_token_whole",
    ),
    CheckConstraint("revoked_by IN ('payer', 'tenant')", name="mandates_revoked_by_valid"),
    CheckConstraint(
        "(revoked_by IS NULL) = (revoked_at IS NULL)", name="mandates_revocation_whole"
    ),
    Index("ix_mandates_tenant_payer_created", "tenant_id", "payer_id", "created_at", "mandate_id"),
)

decisions = Table(
    "decisions",
    metadata,
    Column("tenant_id", String, ForeignKey("tenants.tenant_id"), primary_key=True),
    Column("decision_id", String, primary_key=True),
    Column("mandate_id", String, nullable=False),
    Column("agent_id", String, nullable=False),
    Column("merchant_id", String, nullable=False),
    Column("amount_minor", BigInteger, nullable=False),
    Column("currency", String(3), nullable=False),
    Column("outcome", String, nullable=False),
    Column("reason_codes", ARRAY(String), nullable=False),
    Column("risk_tier", String, nullable=False),
    Column("pack_id", String, nullable=False),
    Column("pack_version", String, nullable=False),
    Column("pack_hash", String, nullable=False),
    Column("audit_record_id", String, nullable=False),
    Column("decided_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(
        ["tenant_id", "mandate_id"], ["mandates.tenant_id", "mandates.mandate_id"]
    ),
    Index("ix_decisions_tenant_mandate_decided", "tenant_id", "mandate_id", "decided_at"),
    Index("ix_decisions_tenant_merchant_outcome", "tenant_id", "merchant_id", "outcome"),
)

audit_records = Table(
    "audit_records",
    metadata,
    Column("tenant_id", String, ForeignKey("tenants.tenant_id"), primary_key=True),
    Column("seq", BigInteger, primary_key=True),
    Column("audit_record_id", String, nullable=False, unique=True),
    Column("kind", String, nullable=False),
    # Only a demo_control record may have none (ADR-0032).
    Column("decision_id", String, nullable=True),
    Column("body", LargeBinary, nullable=False),
    Column("prev_hash", String, nullable=False),
    Column("record_hash", String, nullable=False),
    # A Decision's records, for the Evidence bundle (#105).
    Index("ix_audit_records_tenant_decision", "tenant_id", "decision_id"),
)

tenant_chain_heads = Table(
    "tenant_chain_heads",
    metadata,
    Column("tenant_id", String, ForeignKey("tenants.tenant_id"), primary_key=True),
    Column("seq", BigInteger, nullable=False),
    Column("record_hash", String, nullable=False),
)

# How many Decisions each Tenant asked for in each UTC minute (core.decision_rate, #385).
decision_windows = Table(
    "decision_windows",
    metadata,
    Column("tenant_id", String, ForeignKey("tenants.tenant_id"), primary_key=True),
    Column("window", BigInteger, primary_key=True),
    Column("count", Integer, nullable=False),
)

consent_requests = Table(
    "consent_requests",
    metadata,
    Column("tenant_id", String, ForeignKey("tenants.tenant_id"), primary_key=True),
    Column("consent_request_id", String, primary_key=True),
    Column("decision_id", String, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(
        ["tenant_id", "decision_id"], ["decisions.tenant_id", "decisions.decision_id"]
    ),
    Index("ux_consent_requests_decision", "tenant_id", "decision_id", unique=True),
    Index("ix_consent_requests_tenant_created", "tenant_id", "created_at", "consent_request_id"),
)

# One row per resolved Consent request, so the first resolution written wins (ADR-0009).
# The evidence is its Audit record; this row is for lookup.
consent_resolutions = Table(
    "consent_resolutions",
    metadata,
    Column("tenant_id", String, primary_key=True),
    Column("consent_request_id", String, primary_key=True),
    Column("decision_id", String, nullable=False),
    Column("status", String, nullable=False),
    Column("resolved_at", DateTime(timezone=True), nullable=False),
    Column("resolved_via", String, nullable=False),
    Column("attestation_method", String, nullable=True),
    Column("attestation_reference", String, nullable=True),
    Column("attestation_captured_at", DateTime(timezone=True), nullable=True),
    Column("audit_record_id", String, nullable=False),
    Column("reason_codes", ARRAY(String), nullable=True),
    ForeignKeyConstraint(
        ["tenant_id", "consent_request_id"],
        ["consent_requests.tenant_id", "consent_requests.consent_request_id"],
    ),
    CheckConstraint(
        "status IN ('approved', 'declined', 'expired', 'blocked')",
        name="ck_consent_resolutions_status",
    ),
    Index("ix_consent_resolutions_status_resolved", "tenant_id", "status", "resolved_at"),
)

# Consent links (ADR-0008): only the token's hash. A newer link revokes older ones.
consent_links = Table(
    "consent_links",
    metadata,
    Column("token_hash", String, primary_key=True),
    Column("tenant_id", String, nullable=False),
    Column("consent_request_id", String, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("revoked_at", DateTime(timezone=True), nullable=True),
    ForeignKeyConstraint(
        ["tenant_id", "consent_request_id"],
        ["consent_requests.tenant_id", "consent_requests.consent_request_id"],
    ),
    Index("ix_consent_links_request", "tenant_id", "consent_request_id"),
)

# The transactional outbox (ADR-0009): events written in the same transaction as the
# work that raised them, and delivered by the relay. `delivered_at` is null until then.
outbox_events = Table(
    "outbox_events",
    metadata,
    Column("tenant_id", String, ForeignKey("tenants.tenant_id"), primary_key=True),
    Column("event_id", String, primary_key=True),
    Column("event_type", String, nullable=False),
    Column("occurred_at", DateTime(timezone=True), nullable=False),
    Column("payload", JSONB, nullable=False),
    # Set once the event is delivered, or given up (then `gave_up` is true).
    Column("delivered_at", DateTime(timezone=True), nullable=True),
    # Tenant webhook retries: failed sends so far, and when the next one is due.
    Column("attempts", Integer, nullable=False, server_default=text("0")),
    Column("next_attempt_at", DateTime(timezone=True), nullable=True),
    Column("gave_up", Boolean, nullable=False, server_default=text("false")),
    Index(
        "ix_outbox_events_undelivered",
        "occurred_at",
        "event_id",
        postgresql_where=text("delivered_at IS NULL"),
    ),
)

# Intent checks (ADR-0007): `content` holds the canonical JSON of the Payer instruction
# and cart that `content_hash` was taken over. It is nullable so the text can be erased
# later; the columns Decisions compare (merchant, MCC, Quoted total) stay.
intent_checks = Table(
    "intent_checks",
    metadata,
    Column("tenant_id", String, ForeignKey("tenants.tenant_id"), primary_key=True),
    Column("intent_id", String, primary_key=True),
    Column("mandate_id", String, nullable=False),
    Column("agent_id", String, nullable=False),
    Column("merchant_id", String, nullable=False),
    Column("merchant_mcc", String(4), nullable=False),
    Column("quoted_total_minor", BigInteger, nullable=False),
    Column("currency", String(3), nullable=False),
    Column("content", LargeBinary, nullable=True),
    Column("content_hash", String, nullable=False),
    Column("verdict", String, nullable=False),
    Column("failure_cause", String, nullable=True),
    Column("model", String, nullable=False),
    Column("prompt_version", String, nullable=False),
    Column("tokens_in", Integer, nullable=True),
    Column("tokens_out", Integer, nullable=True),
    Column("cost_usd_micros", BigInteger, nullable=True),
    Column("latency_ms", Integer, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(
        ["tenant_id", "mandate_id"], ["mandates.tenant_id", "mandates.mandate_id"]
    ),
    CheckConstraint("verdict IN ('match', 'mismatch', 'unknown')", name="intent_verdict_valid"),
    CheckConstraint(
        "(failure_cause IS NULL) OR (verdict = 'unknown')", name="intent_cause_means_unknown"
    ),
)

payments = Table(
    "payments",
    metadata,
    Column("tenant_id", String, ForeignKey("tenants.tenant_id"), primary_key=True),
    Column("payment_id", String, primary_key=True),
    Column("decision_id", String, nullable=False),
    Column("mandate_id", String, nullable=False),
    Column("amount_minor", BigInteger, nullable=False),
    Column("currency", String(3), nullable=False),
    Column("rail", String, nullable=False),
    Column("status", String, nullable=False),
    Column("rail_payment_id", String, nullable=True),
    Column("failure_code", String, nullable=True),
    Column("debit_after", DateTime(timezone=True), nullable=True),
    Column("instrument_kind", String, nullable=False, server_default="card"),
    Column("approve_by", DateTime(timezone=True), nullable=True),
    Column("upi_address", String, nullable=True),  # masked (non-negotiable 7)
    Column("debit_sent_at", DateTime(timezone=True), nullable=True),  # #331
    Column("late_captured_at", DateTime(timezone=True), nullable=True),  # #344
    Column("late_capture_rail_payment_id", String, nullable=True),  # #344
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(
        ["tenant_id", "decision_id"], ["decisions.tenant_id", "decisions.decision_id"]
    ),
    CheckConstraint("instrument_kind IN ('card', 'upi_once')", name="payments_instrument_kind"),
    # The window-end step's lookup of UPI Payments the Payer never approved (#302).
    Index("ix_payments_status_approve_by", "status", "approve_by"),
    # One Payment per Decision (ADR-0014).
    Index("ux_payments_tenant_decision", "tenant_id", "decision_id", unique=True),
    CheckConstraint("status IN ('scheduled', 'captured', 'failed')", name="payments_status"),
    # The reconciliation sweep's lookup (#82).
    Index("ix_payments_status_created", "status", "created_at"),
    # The debit step's lookup of Payments whose notice period has ended.
    Index("ix_payments_status_debit_after", "status", "debit_after"),
    CheckConstraint("amount_minor > 0", name="payments_amount_positive"),
)

# Voids (#80): looked up by Decision; the Audit record of kind `void` is the evidence.
# Demo controls (ADR-0032): append-only, one row per control, each with its Audit record.
demo_controls = Table(
    "demo_controls",
    metadata,
    Column("tenant_id", String, ForeignKey("tenants.tenant_id"), primary_key=True),
    Column("control_id", String, primary_key=True),
    Column("kind", String, nullable=False),
    Column("target_id", String, nullable=False),
    # A switch runs before any Decision, so it has none (#281).
    Column("decision_id", String, nullable=True),
    Column("at", DateTime(timezone=True), nullable=False),
    Column("audit_record_id", String, nullable=False),
    ForeignKeyConstraint(
        ["tenant_id", "decision_id"], ["decisions.tenant_id", "decisions.decision_id"]
    ),
    CheckConstraint(
        "kind IN ('expire_consent', 'expire_payment_window', 'expire_notice', "
        "'expire_dispute', 'expire_refund_window', 'settle_now', 'expire_intent', "
        "'ai_off', 'rail_declining', 'lose_payment', 'rail_down')",
        name="demo_controls_kind",
    ),
    Index("ix_demo_controls_target", "tenant_id", "kind", "target_id"),
)

voids = Table(
    "voids",
    metadata,
    Column("tenant_id", String, ForeignKey("tenants.tenant_id"), primary_key=True),
    Column("decision_id", String, primary_key=True),
    Column("via", String, nullable=False),
    Column("payment_id", String, nullable=True),
    Column("voided_at", DateTime(timezone=True), nullable=False),
    Column("audit_record_id", String, nullable=False),
    ForeignKeyConstraint(
        ["tenant_id", "decision_id"], ["decisions.tenant_id", "decisions.decision_id"]
    ),
    CheckConstraint("via IN ('tenant_api', 'payment_failed')", name="voids_via"),
)

# Rail events acted on (#81), kept so a redelivery is recognised. Ids, status and failure
# code only: never the payload (non-negotiable 7).
rail_events = Table(
    "rail_events",
    metadata,
    Column("tenant_id", String, ForeignKey("tenants.tenant_id"), primary_key=True),
    Column("event_id", String, primary_key=True),
    Column("event_type", String, nullable=False),
    Column("payment_id", String, nullable=False),
    Column("rail_payment_id", String, nullable=False),
    Column("status", String, nullable=False),
    Column("failure_code", String, nullable=True),
    Column("received_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(
        ["tenant_id", "payment_id"], ["payments.tenant_id", "payments.payment_id"]
    ),
    CheckConstraint("status IN ('captured', 'failed')", name="rail_events_status"),
)

# Tenant webhook endpoints: one per Tenant. The signing secret is stored encrypted with the
# key from settings, never in plaintext (ADR-0015).
webhook_endpoints = Table(
    "webhook_endpoints",
    metadata,
    Column("tenant_id", String, ForeignKey("tenants.tenant_id"), primary_key=True),
    Column("url", String, nullable=False),
    Column("secret_ciphertext", String, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("secret_rotated_at", DateTime(timezone=True), nullable=False),
)

# Disputes (#105): one per Payment. The Payer statement is kept here, never in the Audit
# chain, which holds only its hash.
disputes = Table(
    "disputes",
    metadata,
    Column("tenant_id", String, ForeignKey("tenants.tenant_id"), primary_key=True),
    Column("dispute_id", String, primary_key=True),
    Column("payment_id", String, nullable=False),
    Column("decision_id", String, nullable=False),
    Column("reason", String, nullable=False),
    Column("respond_by", DateTime(timezone=True), nullable=False),
    Column("payer_statement", String, nullable=True),
    Column("status", String, nullable=False),
    Column("opened_seq", BigInteger, nullable=False),
    # Sign-off (#108): all set together, or none.
    Column("reviewer_id", String, nullable=True),
    Column("reviewer_name", String, nullable=True),
    Column("signed_off_version", Integer, nullable=True),
    Column("signed_off_pack_hash", String, nullable=True),
    Column("signed_off_at", DateTime(timezone=True), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(
        ["tenant_id", "payment_id"], ["payments.tenant_id", "payments.payment_id"]
    ),
    # One Dispute per Payment.
    Index("ux_disputes_tenant_payment", "tenant_id", "payment_id", unique=True),
    CheckConstraint(
        "status IN ('open', 'in_review', 'ready', 'expired', 'withdrawn')",
        name="disputes_status",
    ),
)

# Refunds (#206): money returned on a captured Payment. The reason's words live here, not
# in the Audit chain, which holds only their hash (ADR-0007).
refunds = Table(
    "refunds",
    metadata,
    Column("tenant_id", String, ForeignKey("tenants.tenant_id"), primary_key=True),
    Column("refund_id", String, primary_key=True),
    Column("payment_id", String, nullable=False),
    Column("decision_id", String, nullable=False),
    Column("mandate_id", String, nullable=False),
    Column("amount_minor", BigInteger, nullable=False),
    Column("currency", String(3), nullable=False),
    Column("reason", String, nullable=True),
    Column("status", String, nullable=False),
    Column("rail_refund_id", String, nullable=True),
    Column("failure_code", String, nullable=True),
    Column("pack_id", String, nullable=False),
    Column("pack_version", String, nullable=False),
    Column("pack_hash", String, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(
        ["tenant_id", "payment_id"], ["payments.tenant_id", "payments.payment_id"]
    ),
    # A Payment's Refunds.
    Index("ix_refunds_tenant_payment", "tenant_id", "payment_id"),
    CheckConstraint("status IN ('pending', 'processed', 'failed')", name="refunds_status"),
    CheckConstraint("amount_minor > 0", name="refunds_amount_positive"),
)

# Evidence packs: one row per version, never changed once written. The body is the pack's
# canonical JSON, kept outside the Audit chain (it may quote the Payer instruction).
evidence_packs = Table(
    "evidence_packs",
    metadata,
    Column("tenant_id", String, ForeignKey("tenants.tenant_id"), primary_key=True),
    Column("dispute_id", String, primary_key=True),
    Column("version", Integer, primary_key=True),
    Column("body", LargeBinary, nullable=False),
    Column("bundle_hash", String, nullable=False),
    Column("built_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(
        ["tenant_id", "dispute_id"], ["disputes.tenant_id", "disputes.dispute_id"]
    ),
)

# Review links (#111): only the token's hash is kept. A newer link for the same Dispute
# revokes the earlier ones; Sign-off through a link uses it up.
review_links = Table(
    "review_links",
    metadata,
    Column("token_hash", String, primary_key=True),
    Column("tenant_id", String, nullable=False),
    Column("dispute_id", String, nullable=False),
    Column("reviewer_id", String, nullable=False),
    Column("reviewer_name", String, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("revoked_at", DateTime(timezone=True), nullable=True),
    Column("used_at", DateTime(timezone=True), nullable=True),
    ForeignKeyConstraint(
        ["tenant_id", "dispute_id"], ["disputes.tenant_id", "disputes.dispute_id"]
    ),
    Index("ix_review_links_dispute", "tenant_id", "dispute_id"),
)

# The Model spend cap (#134, ADR-0020): model calls counted per Tenant, purpose and UTC
# day. Each count commits on its own, outside the Tenant transaction around the call.
model_calls = Table(
    "model_calls",
    metadata,
    Column("tenant_id", String, ForeignKey("tenants.tenant_id"), primary_key=True),
    Column("purpose", String, primary_key=True),
    Column("day", Date, primary_key=True),
    Column("calls", Integer, nullable=False),
    CheckConstraint("calls >= 1", name="model_calls_counted"),
)
