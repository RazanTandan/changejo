"""reliability (V2)

Retries and conditional requests. Existing rows get exactly V1's behavior:
monitors have no retry in progress and no stored validators (so their next
check is a normal, unconditional request); every existing check run was a
first attempt, not a 304, with no retry scheduled.

Revision ID: 2fed9d6af79e
Revises: 0b0f82a0b7cd
Create Date: 2026-12-27 21:47:27.102791

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "2fed9d6af79e"
down_revision: str | Sequence[str] | None = "0b0f82a0b7cd"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("check_runs", schema=None) as batch_op:
        batch_op.add_column(sa.Column("attempt", sa.Integer(), server_default="1", nullable=False))
        batch_op.add_column(
            sa.Column("not_modified", sa.Boolean(), server_default=sa.text("0"), nullable=False)
        )
        batch_op.add_column(sa.Column("retry_after_seconds", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("retry_at", sa.DateTime(), nullable=True))
        batch_op.create_check_constraint(op.f("ck_check_runs_attempt_positive"), "attempt >= 1")

    with op.batch_alter_table("monitors", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("retry_attempt", sa.Integer(), server_default="0", nullable=False)
        )
        batch_op.add_column(sa.Column("http_etag", sa.String(length=200), nullable=True))
        batch_op.add_column(sa.Column("http_last_modified", sa.String(length=200), nullable=True))
        batch_op.add_column(sa.Column("http_validators_url", sa.String(length=8192), nullable=True))
        batch_op.create_check_constraint(
            op.f("ck_monitors_retry_attempt_not_negative"), "retry_attempt >= 0"
        )


def downgrade() -> None:
    """Downgrade schema (drops the V2 retry and conditional-request state)."""
    with op.batch_alter_table("monitors", schema=None) as batch_op:
        batch_op.drop_constraint(op.f("ck_monitors_retry_attempt_not_negative"), type_="check")
        batch_op.drop_column("http_validators_url")
        batch_op.drop_column("http_last_modified")
        batch_op.drop_column("http_etag")
        batch_op.drop_column("retry_attempt")

    with op.batch_alter_table("check_runs", schema=None) as batch_op:
        batch_op.drop_constraint(op.f("ck_check_runs_attempt_positive"), type_="check")
        batch_op.drop_column("retry_at")
        batch_op.drop_column("retry_after_seconds")
        batch_op.drop_column("not_modified")
        batch_op.drop_column("attempt")
