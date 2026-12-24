"""Per-Tenant Decision counters, one row per Tenant per UTC minute (#385): the limit on
Decisions a minute is counted here so it holds across API workers.

Revision ID: 0035_decision_windows
Revises: 0034_external_refs
Create Date: 2026-12-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0035_decision_windows"
down_revision: str | None = "0034_external_refs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "decision_windows",
        sa.Column("tenant_id", sa.String, sa.ForeignKey("tenants.tenant_id"), primary_key=True),
        sa.Column("window", sa.BigInteger, primary_key=True),
        sa.Column("count", sa.Integer, nullable=False),
    )


def downgrade() -> None:
    # Counters are throwaway rate bookkeeping, not evidence.
    op.drop_table("decision_windows")
