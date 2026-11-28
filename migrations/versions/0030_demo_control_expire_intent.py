"""The Intent check usable-age Demo control (#294, ADR-0032): one more `demo_controls`
kind. Existing rows are untouched.

Downgrading fails while any `expire_intent` control exists, since the narrower check
would reject it.

Revision ID: 0030_demo_control_expire_intent
Revises: 0029_demo_control_settle_now
Create Date: 2026-11-29
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0030_demo_control_expire_intent"
down_revision: str | None = "0029_demo_control_settle_now"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_KINDS = (
    "kind IN ('expire_consent', 'expire_payment_window', 'expire_notice', "
    "'expire_dispute', 'expire_refund_window', 'settle_now', 'expire_intent', "
    "'ai_off', 'rail_declining', 'lose_payment', 'rail_down')"
)
_KINDS_BEFORE = (
    "kind IN ('expire_consent', 'expire_payment_window', 'expire_notice', "
    "'expire_dispute', 'expire_refund_window', 'settle_now', 'ai_off', "
    "'rail_declining', 'lose_payment', 'rail_down')"
)


def upgrade() -> None:
    op.drop_constraint("demo_controls_kind", "demo_controls", type_="check")
    op.create_check_constraint("demo_controls_kind", "demo_controls", _KINDS)


def downgrade() -> None:
    op.drop_constraint("demo_controls_kind", "demo_controls", type_="check")
    op.create_check_constraint("demo_controls_kind", "demo_controls", _KINDS_BEFORE)
