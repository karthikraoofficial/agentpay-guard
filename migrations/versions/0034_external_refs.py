"""An External ref on Payers and Agents (#374): the company's own ID, unique per Tenant when
set. Existing rows have none.

Revision ID: 0034_external_refs
Revises: 0033_payments_late_capture
Create Date: 2026-12-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0034_external_refs"
down_revision: str | None = "0033_payments_late_capture"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    for table in ("payers", "agents"):
        op.add_column(table, sa.Column("external_ref", sa.String, nullable=True))
        op.create_index(
            f"{table}_external_ref_unique",
            table,
            ["tenant_id", "external_ref"],
            unique=True,
            postgresql_where=sa.text("external_ref IS NOT NULL"),
        )


def downgrade() -> None:
    # A company's own IDs are its data, not ours to drop silently.
    for table in ("payers", "agents"):
        used = op.get_bind().scalar(
            sa.text(f"SELECT count(*) FROM {table} WHERE external_ref IS NOT NULL")  # noqa: S608
        )
        if used:
            raise RuntimeError(f"{used} {table} carry an external_ref; not dropping it")
    for table in ("agents", "payers"):
        op.drop_index(f"{table}_external_ref_unique", table_name=table)
        op.drop_column(table, "external_ref")
