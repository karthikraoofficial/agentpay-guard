"""One-time UPI Payments (#302, ADR-0034): a Mandate's Rail token's Instrument kind, and
each Payment's, when a UPI Payment's Payer must have approved it by, and the Payer's UPI
address, masked. Existing Mandates and Payments are cards (NULL on a Mandate).

Revision ID: 0031_payments_upi_once
Revises: 0030_demo_control_expire_intent
Create Date: 2026-11-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0031_payments_upi_once"
down_revision: str | None = "0030_demo_control_expire_intent"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("mandates", sa.Column("rail_instrument_kind", sa.String(), nullable=True))
    op.create_check_constraint(
        "mandates_rail_instrument_kind", "mandates", "rail_instrument_kind = 'upi_once'"
    )
    op.add_column(
        "payments",
        sa.Column("instrument_kind", sa.String(), nullable=False, server_default="card"),
    )
    op.add_column("payments", sa.Column("approve_by", sa.DateTime(timezone=True), nullable=True))
    op.add_column("payments", sa.Column("upi_address", sa.String(), nullable=True))
    op.create_check_constraint(
        "payments_instrument_kind", "payments", "instrument_kind IN ('card', 'upi_once')"
    )
    # The window-end step's lookup of UPI Payments the Payer never approved.
    op.create_index("ix_payments_status_approve_by", "payments", ["status", "approve_by"])


def downgrade() -> None:
    op.drop_index("ix_payments_status_approve_by", table_name="payments")
    op.drop_constraint("payments_instrument_kind", "payments", type_="check")
    op.drop_column("payments", "upi_address")
    op.drop_column("payments", "approve_by")
    op.drop_column("payments", "instrument_kind")
    op.drop_constraint("mandates_rail_instrument_kind", "mandates", type_="check")
    op.drop_column("mandates", "rail_instrument_kind")
