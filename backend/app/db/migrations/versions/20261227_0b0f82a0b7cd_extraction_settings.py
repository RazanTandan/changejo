"""extraction settings (V2)

Adds each monitor's extraction mode and expression, and a snapshot of them on
every observation. Existing rows get ``html_full_page`` and no expression,
which is exactly how V1 made them, so V1 monitors keep working unchanged.

The value lists are written out here on purpose: a migration must keep doing
the same thing even if application code changes later.

Revision ID: 0b0f82a0b7cd
Revises: 3850e5ca951b
Create Date: 2026-12-27 19:35:41.095789

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0b0f82a0b7cd"
down_revision: str | Sequence[str] | None = "3850e5ca951b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_MODE_VALID = (
    "extraction_mode IN ('html_full_page', 'html_css_selector', 'html_xpath', "
    "'json_full', 'json_path')"
)
_EXPRESSION_MATCHES_MODE = (
    "(extraction_mode IN ('html_css_selector', 'html_xpath', 'json_path'))"
    " = (extraction_expression IS NOT NULL)"
)


def upgrade() -> None:
    """Upgrade schema."""
    for table in ("monitors", "observations"):
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.add_column(
                sa.Column(
                    "extraction_mode",
                    sa.String(length=30),
                    server_default="html_full_page",
                    nullable=False,
                )
            )
            batch_op.add_column(
                sa.Column("extraction_expression", sa.String(length=1000), nullable=True)
            )
            if table == "observations":
                batch_op.add_column(sa.Column("match_count", sa.Integer(), nullable=True))
            batch_op.create_check_constraint(op.f(f"ck_{table}_extraction_mode_valid"), _MODE_VALID)
            batch_op.create_check_constraint(
                op.f(f"ck_{table}_extraction_expression_matches_mode"), _EXPRESSION_MATCHES_MODE
            )


def downgrade() -> None:
    """Downgrade schema (drops the V2 extraction settings and snapshots)."""
    for table in ("observations", "monitors"):
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.drop_constraint(
                op.f(f"ck_{table}_extraction_expression_matches_mode"), type_="check"
            )
            batch_op.drop_constraint(op.f(f"ck_{table}_extraction_mode_valid"), type_="check")
            if table == "observations":
                batch_op.drop_column("match_count")
            batch_op.drop_column("extraction_expression")
            batch_op.drop_column("extraction_mode")
