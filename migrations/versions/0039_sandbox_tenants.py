"""Sandbox Tenants from self-serve signup, and disabled Tenants (#386).

Revision ID: 0039_sandbox_tenants
Revises: 0038_console_sign_in
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0039_sandbox_tenants"
down_revision: str | None = "0038_console_sign_in"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "tenants",
        sa.Column("sandbox", sa.Boolean, nullable=False, server_default=sa.false()),
    )
    op.add_column("tenants", sa.Column("disabled_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "tenants", sa.Column("sandbox_keys_issued_at", sa.DateTime(timezone=True), nullable=True)
    )
    # The signup limit counts the sandboxes made in the last day.
    op.create_index(
        "tenants_sandbox_created", "tenants", ["created_at"], postgresql_where=sa.text("sandbox")
    )


def downgrade() -> None:
    # Dropping disabled_at would not bring revoked keys back, but forgetting which Tenants
    # are sandboxes would let one reach a real rail.
    bind = op.get_bind()
    if bind.execute(sa.text("SELECT count(*) FROM tenants WHERE sandbox")).scalar_one():
        raise RuntimeError("Sandbox Tenants exist; downgrading would let them reach a real rail.")
    op.drop_index("tenants_sandbox_created", table_name="tenants")
    op.drop_column("tenants", "sandbox_keys_issued_at")
    op.drop_column("tenants", "disabled_at")
    op.drop_column("tenants", "sandbox")
