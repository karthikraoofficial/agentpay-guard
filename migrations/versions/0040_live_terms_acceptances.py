"""Acceptances of the live terms an owner accepts before minting a live key (#388).

Revision ID: 0040_live_terms_acceptances
Revises: 0039_sandbox_tenants
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0040_live_terms_acceptances"
down_revision: str | None = "0039_sandbox_tenants"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "live_terms_acceptances",
        sa.Column("tenant_id", sa.String, sa.ForeignKey("tenants.tenant_id"), primary_key=True),
        sa.Column("version", sa.String, primary_key=True),
        sa.Column("terms_hash", sa.String, nullable=False),
        sa.Column("user_id", sa.String, nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "user_id"], ["console_users.tenant_id", "console_users.user_id"]
        ),
    )


def downgrade() -> None:
    # An acceptance is the record that a live key was allowed: never drop one.
    bind = op.get_bind()
    if bind.execute(sa.text("SELECT count(*) FROM live_terms_acceptances")).scalar_one():
        raise RuntimeError("Live terms acceptances exist; they are records, not settings.")
    op.drop_table("live_terms_acceptances")
