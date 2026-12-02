"""A Late capture (#344): when the rail reported a capture for a Payment after it failed,
and the rail's id for that payment, so an operator can refund it at the rail. Existing
Payments have none: before this, a late capture was only logged.

Revision ID: 0033_payments_late_capture
Revises: 0032_payments_debit_sent_at
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0033_payments_late_capture"
down_revision: str | None = "0032_payments_debit_sent_at"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "payments", sa.Column("late_captured_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("payments", sa.Column("late_capture_rail_payment_id", sa.String, nullable=True))


def downgrade() -> None:
    # Money moved for these with no Payment to show for it: keep the record.
    late = op.get_bind().scalar(
        sa.text("SELECT count(*) FROM payments WHERE late_captured_at IS NOT NULL")
    )
    if late:
        raise RuntimeError(f"{late} Payment(s) were captured after failing; not dropping that record")
    op.drop_column("payments", "late_capture_rail_payment_id")
    op.drop_column("payments", "late_captured_at")
