"""ignore rule counts (V3)

Adds ``observations.ignored_counts``: for each ignore rule of the version's
settings, how many elements or values it removed. Every existing version was
made without ignore rules, so it gets NULL ("no rules"), which is true.

Revision ID: b2863213b015
Revises: 0f74da1b5d78
Create Date: 2026-12-28 14:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b2863213b015"
down_revision: str | Sequence[str] | None = "0f74da1b5d78"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COUNTS_IS_LIST = (
    "ignored_counts IS NULL OR (CASE WHEN json_valid(ignored_counts)"
    " THEN json_type(ignored_counts) = 'array' ELSE 0 END)"
)


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("observations", schema=None) as batch_op:
        batch_op.add_column(sa.Column("ignored_counts", sa.JSON(), nullable=True))
        batch_op.create_check_constraint(
            op.f("ck_observations_ignored_counts_is_list"), _COUNTS_IS_LIST
        )


def downgrade() -> None:
    """Downgrade schema (drops the ignore rule counts)."""
    with op.batch_alter_table("observations", schema=None) as batch_op:
        batch_op.drop_constraint(op.f("ck_observations_ignored_counts_is_list"), type_="check")
        batch_op.drop_column("ignored_counts")
