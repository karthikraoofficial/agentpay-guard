"""Mandate templates, and the template a Mandate came from (#382).

Revision ID: 0037_mandate_templates
Revises: 0036_agent_bound_keys
Create Date: 2026-12-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0037_mandate_templates"
down_revision: str | None = "0036_agent_bound_keys"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "mandate_templates",
        sa.Column("tenant_id", sa.String, sa.ForeignKey("tenants.tenant_id"), primary_key=True),
        sa.Column("template_id", sa.String, primary_key=True),
        sa.Column("name", sa.String, nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("per_txn_cap_minor", sa.BigInteger, nullable=False),
        sa.Column("monthly_cap_minor", sa.BigInteger, nullable=False),
        sa.Column("allowed_mccs", postgresql.ARRAY(sa.String), nullable=False),
        sa.Column("validity_days", sa.Integer, nullable=False),
        sa.Column("allowed_agent_ids", postgresql.ARRAY(sa.String), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("tenant_id", "name", name="mandate_templates_name_unique"),
    )
    op.add_column("mandates", sa.Column("template_id", sa.String, nullable=True))
    op.create_foreign_key(
        "mandates_template_fkey",
        "mandates",
        "mandate_templates",
        ["tenant_id", "template_id"],
        ["tenant_id", "template_id"],
    )


def downgrade() -> None:
    # A Mandate's record of where its terms came from is not recoverable once dropped.
    used = op.get_bind().execute(
        sa.text("SELECT count(*) FROM mandates WHERE template_id IS NOT NULL")
    )
    if used.scalar_one():
        raise RuntimeError("Mandates made from templates exist; downgrading would lose that.")
    op.drop_constraint("mandates_template_fkey", "mandates", type_="foreignkey")
    op.drop_column("mandates", "template_id")
    op.drop_table("mandate_templates")
