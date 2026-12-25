"""Console users, sign-in links and sessions (#384).

Revision ID: 0038_console_sign_in
Revises: 0037_mandate_templates
Create Date: 2026-12-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0038_console_sign_in"
down_revision: str | None = "0037_mandate_templates"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_USER = ["tenant_id", "user_id"]
_USER_REF = ["console_users.tenant_id", "console_users.user_id"]


def upgrade() -> None:
    op.create_table(
        "console_users",
        sa.Column("tenant_id", sa.String, sa.ForeignKey("tenants.tenant_id"), primary_key=True),
        sa.Column("user_id", sa.String, primary_key=True),
        sa.Column("email", sa.String, nullable=False, unique=True),
        sa.Column("role", sa.String, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("role IN ('owner', 'member')", name="console_users_role_valid"),
    )
    op.create_table(
        "console_sign_in_links",
        sa.Column("token_hash", sa.String, primary_key=True),
        sa.Column("tenant_id", sa.String, nullable=False),
        sa.Column("user_id", sa.String, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(_USER, _USER_REF),
    )
    op.create_index(
        "ix_console_sign_in_links_user", "console_sign_in_links", ["tenant_id", "user_id"]
    )
    op.create_table(
        "console_sessions",
        sa.Column("token_hash", sa.String, primary_key=True),
        sa.Column("tenant_id", sa.String, nullable=False),
        sa.Column("user_id", sa.String, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(_USER, _USER_REF),
    )


def downgrade() -> None:
    # Sign-in links and sessions are throwaway; users are kept data, so refuse to drop them.
    if op.get_bind().execute(sa.text("SELECT count(*) FROM console_users")).scalar_one():
        raise RuntimeError("Console users exist; downgrading would delete them.")
    op.drop_table("console_sessions")
    op.drop_table("console_sign_in_links")
    op.drop_table("console_users")
