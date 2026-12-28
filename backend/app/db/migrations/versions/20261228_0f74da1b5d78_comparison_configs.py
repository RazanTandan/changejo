"""comparison settings versions (V3)

Adds ``comparison_configs`` (one row per version of a monitor's comparison
settings) and, on every observation, the version that produced it, the
compared text and the comparison format.

Existing data, without rewriting any text or hash:

- Each monitor's settings history is rebuilt from its saved versions: in
  check order, every run of versions made with the same extraction settings
  becomes one settings version (so whole page -> CSS -> whole page gives
  versions 1, 2, 3). If the monitor's current settings differ from those of
  its last saved version (an edit not checked yet), or it has no saved
  version, they become the next version. No ignore rules, no options: exactly
  what V1/V2 compared.
- Every observation points to the version of its period. Its compared text is
  its extracted text (``comparison_text`` NULL), so ``content_hash`` stays
  right, and its comparison format is ``text-1`` (HTML) or ``json-1`` (JSON),
  which is what V1/V2 produced. A monitor's next check therefore compares
  with its last saved version as before: no new baseline, no false change.

A version's ``created_at`` is when it started being used: the monitor's
creation for the first one, otherwise the first saved version of its period
(or the monitor's last edit, for current settings not checked yet).

The value lists are written out here on purpose: a migration must keep doing
the same thing even if application code changes later.

Revision ID: 0f74da1b5d78
Revises: 2fed9d6af79e
Create Date: 2026-12-28 12:00:00.000000

"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0f74da1b5d78"
down_revision: str | Sequence[str] | None = "2fed9d6af79e"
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
_RULES_IS_LIST = (
    "CASE WHEN json_valid(ignore_rules) THEN json_type(ignore_rules) = 'array' ELSE 0 END"
)
_NORMALIZATION_IS_OBJECT = (
    "CASE WHEN json_valid(normalization) THEN json_type(normalization) = 'object' ELSE 0 END"
)


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "comparison_configs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("monitor_id", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("extraction_mode", sa.String(length=30), nullable=False),
        sa.Column("extraction_expression", sa.String(length=1000), nullable=True),
        sa.Column("ignore_rules", sa.JSON(), server_default="[]", nullable=False),
        sa.Column("normalization", sa.JSON(), server_default="{}", nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            _EXPRESSION_MATCHES_MODE,
            name=op.f("ck_comparison_configs_extraction_expression_matches_mode"),
        ),
        sa.CheckConstraint(_MODE_VALID, name=op.f("ck_comparison_configs_extraction_mode_valid")),
        sa.CheckConstraint(_RULES_IS_LIST, name=op.f("ck_comparison_configs_ignore_rules_is_list")),
        sa.CheckConstraint(
            _NORMALIZATION_IS_OBJECT, name=op.f("ck_comparison_configs_normalization_is_object")
        ),
        sa.CheckConstraint("version >= 1", name=op.f("ck_comparison_configs_version_positive")),
        sa.ForeignKeyConstraint(
            ["monitor_id"],
            ["monitors.id"],
            name=op.f("fk_comparison_configs_monitor_id_monitors"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_comparison_configs")),
        sa.UniqueConstraint("monitor_id", "id", name=op.f("uq_comparison_configs_monitor_id_id")),
        sa.UniqueConstraint(
            "monitor_id", "version", name=op.f("uq_comparison_configs_monitor_id_version")
        ),
    )
    with op.batch_alter_table("observations", schema=None) as batch_op:
        batch_op.add_column(sa.Column("config_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("comparison_text", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("comparison_format", sa.String(length=20), nullable=True))

    _record_existing_settings(op.get_bind())

    with op.batch_alter_table("observations", schema=None) as batch_op:
        batch_op.alter_column("config_id", existing_type=sa.Integer(), nullable=False)
        batch_op.alter_column(
            "comparison_format", existing_type=sa.String(length=20), nullable=False
        )
        batch_op.create_foreign_key(
            "fk_observations_comparison_config",
            "comparison_configs",
            ["monitor_id", "config_id"],
            ["monitor_id", "id"],
            ondelete="CASCADE",
        )


def _record_existing_settings(connection: sa.Connection) -> None:
    monitors = connection.execute(
        sa.text(
            "SELECT id, extraction_mode, extraction_expression, created_at, updated_at"
            " FROM monitors ORDER BY id"
        )
    ).all()
    for monitor in monitors:
        current = (monitor.extraction_mode, monitor.extraction_expression)
        # [settings, started_at, observation ids], in the order they were used.
        periods: list[list[Any]] = []
        rows = connection.execute(
            sa.text(
                "SELECT id, extraction_mode, extraction_expression, fetched_at"
                " FROM observations WHERE monitor_id = :monitor"
                " ORDER BY url_revision, fetched_at, id"
            ),
            {"monitor": monitor.id},
        ).all()
        for row in rows:
            settings = (row.extraction_mode, row.extraction_expression)
            if not periods or periods[-1][0] != settings:
                started = row.fetched_at if periods else monitor.created_at
                periods.append([settings, started, []])
            periods[-1][2].append(row.id)
        if not periods or periods[-1][0] != current:
            started = max(monitor.updated_at, periods[-1][1]) if periods else monitor.created_at
            periods.append([current, started, []])

        for version, ((mode, expression), started, observation_ids) in enumerate(periods, 1):
            config_id = connection.execute(
                sa.text(
                    "INSERT INTO comparison_configs (monitor_id, version, extraction_mode,"
                    " extraction_expression, ignore_rules, normalization, created_at)"
                    " VALUES (:monitor, :version, :mode, :expression, '[]', '{}', :started)"
                ),
                {
                    "monitor": monitor.id,
                    "version": version,
                    "mode": mode,
                    "expression": expression,
                    "started": started,
                },
            ).lastrowid
            if observation_ids:
                connection.execute(
                    sa.text("UPDATE observations SET config_id = :config WHERE id = :id"),
                    [{"config": config_id, "id": obs_id} for obs_id in observation_ids],
                )

    connection.execute(
        sa.text(
            "UPDATE observations SET comparison_format = CASE"
            " WHEN extraction_mode IN ('json_full', 'json_path') THEN 'json-1'"
            " ELSE 'text-1' END"
        )
    )


def downgrade() -> None:
    """Downgrade schema (drops the V3 settings versions and compared texts)."""
    with op.batch_alter_table("observations", schema=None) as batch_op:
        batch_op.drop_constraint("fk_observations_comparison_config", type_="foreignkey")
        batch_op.drop_column("comparison_format")
        batch_op.drop_column("comparison_text")
        batch_op.drop_column("config_id")
    op.drop_table("comparison_configs")
