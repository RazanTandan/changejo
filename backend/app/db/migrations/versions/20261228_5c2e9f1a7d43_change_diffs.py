"""change diffs (V3)

Adds to ``change_events`` which diffs an event has (``diff_format``) and, for
JSON monitors, the structural JSON diff (``json_diff``) and its counts of
added, removed and changed paths. Every existing event has the line diff
only: it gets "unified-1" and NULLs, which is true, and keeps showing exactly
as before.

Revision ID: 5c2e9f1a7d43
Revises: b2863213b015
Create Date: 2026-12-28 18:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "5c2e9f1a7d43"
down_revision: str | Sequence[str] | None = "b2863213b015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_FORMAT_VALID = "diff_format IN ('unified-1', 'json-1')"
_JSON_DIFF_PRESENT = (
    "(diff_format = 'json-1' AND json_diff IS NOT NULL AND paths_added IS NOT NULL"
    " AND paths_removed IS NOT NULL AND paths_changed IS NOT NULL)"
    " OR (diff_format = 'unified-1' AND json_diff IS NULL AND paths_added IS NULL"
    " AND paths_removed IS NULL AND paths_changed IS NULL)"
)
_JSON_DIFF_IS_OBJECT = (
    "json_diff IS NULL OR (CASE WHEN json_valid(json_diff)"
    " THEN json_type(json_diff) = 'object' ELSE 0 END)"
)


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("change_events", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "diff_format", sa.String(length=20), server_default="unified-1", nullable=False
            )
        )
        batch_op.add_column(sa.Column("json_diff", sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column("paths_added", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("paths_removed", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("paths_changed", sa.Integer(), nullable=True))
        batch_op.create_check_constraint(op.f("ck_change_events_diff_format_valid"), _FORMAT_VALID)
        batch_op.create_check_constraint(
            op.f("ck_change_events_json_diff_matches_format"), _JSON_DIFF_PRESENT
        )
        batch_op.create_check_constraint(
            op.f("ck_change_events_json_diff_is_object"), _JSON_DIFF_IS_OBJECT
        )


def downgrade() -> None:
    """Downgrade schema (drops the structural diffs; the line diffs stay)."""
    with op.batch_alter_table("change_events", schema=None) as batch_op:
        batch_op.drop_constraint(op.f("ck_change_events_json_diff_is_object"), type_="check")
        batch_op.drop_constraint(op.f("ck_change_events_json_diff_matches_format"), type_="check")
        batch_op.drop_constraint(op.f("ck_change_events_diff_format_valid"), type_="check")
        batch_op.drop_column("paths_changed")
        batch_op.drop_column("paths_removed")
        batch_op.drop_column("paths_added")
        batch_op.drop_column("json_diff")
        batch_op.drop_column("diff_format")
