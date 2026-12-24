"""API keys can be bound to one Agent and can be revoked (#375).

Revision ID: 0036_agent_bound_keys
Revises: 0035_decision_windows
Create Date: 2026-12-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0036_agent_bound_keys"
down_revision: str | None = "0035_decision_windows"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("api_keys", sa.Column("agent_id", sa.String, nullable=True))
    op.add_column("api_keys", sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True))
    op.create_foreign_key(
        "api_keys_agent_fkey",
        "api_keys",
        "agents",
        ["tenant_id", "agent_id"],
        ["tenant_id", "agent_id"],
    )


def downgrade() -> None:
    # Dropping the columns would bring a revoked key back to life and widen a bound one.
    bind = op.get_bind()
    used = bind.execute(
        sa.text("SELECT count(*) FROM api_keys WHERE revoked_at IS NOT NULL OR agent_id IS NOT NULL")
    )
    if used.scalar_one():
        raise RuntimeError("Revoked or Agent-bound API keys exist; downgrading would widen them.")
    op.drop_constraint("api_keys_agent_fkey", "api_keys", type_="foreignkey")
    op.drop_column("api_keys", "revoked_at")
    op.drop_column("api_keys", "agent_id")
