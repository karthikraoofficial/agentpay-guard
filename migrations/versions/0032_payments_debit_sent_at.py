"""When the Guard was about to send a Payment's card debit (#331, ADR-0017), saved before
sending it. Existing Payments have none: for a debit an older worker sent, Razorpay's order
is the only record.

Revision ID: 0032_payments_debit_sent_at
Revises: 0031_payments_upi_once
Create Date: 2026-12-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0032_payments_debit_sent_at"
down_revision: str | None = "0031_payments_upi_once"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("payments", sa.Column("debit_sent_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    # A debit whose outcome is unknown could be sent again without it.
    unknown = op.get_bind().scalar(
        sa.text(
            "SELECT count(*) FROM payments WHERE status = 'scheduled' "
            "AND rail_payment_id IS NULL AND debit_sent_at IS NOT NULL"
        )
    )
    if unknown:
        raise RuntimeError(f"{unknown} Payment(s) may have been debited; not dropping that record")
    op.drop_column("payments", "debit_sent_at")
