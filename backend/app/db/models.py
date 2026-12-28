"""Database tables.

Relationships (all owned by a Monitor; deleting a Monitor deletes its history):

    Monitor 1──* ComparisonConfig  one row per version of the comparison settings (V3)
    Monitor 1──* CheckRun        one row per check attempt (success or failure)
    Monitor 1──* Observation     one row per *successful* fetch that produced new text
    ComparisonConfig 1──* Observation  the settings version that produced the text
    Monitor 1──* ChangeEvent     links the previous and current Observation when text changed
    CheckRun *──1 Observation    the observation a run created (baseline/changed) or
                                 confirmed (unchanged); NULL for failed runs

Deletion is enforced by the database (ON DELETE CASCADE) as well as the ORM,
so history can never be left orphaned.
"""

import enum
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, UTCDateTime, utcnow

# Column size limits (also enforced by API validation).
NAME_MAX_LENGTH = 200
URL_MAX_LENGTH = 8192  # hard ceiling; the configured APP_MAX_URL_LENGTH is lower
ERROR_MESSAGE_MAX_LENGTH = 500
EXPRESSION_MAX_LENGTH = 1000  # CSS selector, XPath, or JSONPath
VALIDATOR_MAX_LENGTH = 200  # ETag or Last-Modified (the fetcher keeps only valid, short ones)


class MonitorStatus(enum.StrEnum):
    PENDING = "pending"  # no successful check yet for the current URL
    UNCHANGED = "unchanged"
    CHANGED = "changed"
    FAILED = "failed"


class CheckRunStatus(enum.StrEnum):
    RUNNING = "running"
    BASELINE = "baseline"  # first successful fetch for the current URL
    UNCHANGED = "unchanged"
    CHANGED = "changed"
    FAILED = "failed"


class ExtractionMode(enum.StrEnum):
    """Which part of the response a monitor compares (see services/extraction_config.py)."""

    HTML_FULL_PAGE = "html_full_page"  # V1 behavior and the default
    HTML_CSS_SELECTOR = "html_css_selector"
    HTML_XPATH = "html_xpath"
    JSON_FULL = "json_full"
    JSON_PATH = "json_path"


class DiffFormat(enum.StrEnum):
    """Which diffs a change event has (see ``ChangeEvent.diff_format``)."""

    UNIFIED_1 = "unified-1"  # the line diff (V1 onwards)
    JSON_1 = "json-1"  # the line diff and a structural JSON diff (V3)


# A change event has a structural JSON diff and its counts exactly when its
# format is "json-1".
_JSON_DIFF_PRESENT = (
    "(diff_format = 'json-1' AND json_diff IS NOT NULL AND paths_added IS NOT NULL"
    " AND paths_removed IS NOT NULL AND paths_changed IS NOT NULL)"
    " OR (diff_format = 'unified-1' AND json_diff IS NULL AND paths_added IS NULL"
    " AND paths_removed IS NULL AND paths_changed IS NULL)"
)


# Modes that need an expression (selector or path); the others must have none.
EXPRESSION_MODES = frozenset(
    {ExtractionMode.HTML_CSS_SELECTOR, ExtractionMode.HTML_XPATH, ExtractionMode.JSON_PATH}
)


def _in_values(column: str, values: type[enum.StrEnum] | frozenset[ExtractionMode]) -> str:
    listed = ", ".join(f"'{member.value}'" for member in values)
    return f"{column} IN ({listed})"


def _extraction_constraints() -> tuple[CheckConstraint, CheckConstraint]:
    """Valid mode, and an expression exactly when the mode needs one."""
    return (
        CheckConstraint(
            _in_values("extraction_mode", ExtractionMode), name="extraction_mode_valid"
        ),
        CheckConstraint(
            f"({_in_values('extraction_mode', EXPRESSION_MODES)})"
            " = (extraction_expression IS NOT NULL)",
            name="extraction_expression_matches_mode",
        ),
    )


class Monitor(Base):
    __tablename__ = "monitors"
    __table_args__ = (
        CheckConstraint("check_interval_seconds > 0", name="interval_positive"),
        CheckConstraint(_in_values("last_status", MonitorStatus), name="last_status_valid"),
        CheckConstraint("url_revision >= 1", name="url_revision_positive"),
        CheckConstraint("retry_attempt >= 0", name="retry_attempt_not_negative"),
        *_extraction_constraints(),
        # Scheduler query: active monitors whose next check is due.
        Index("ix_monitors_due", "is_active", "next_check_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(NAME_MAX_LENGTH))
    url: Mapped[str] = mapped_column(String(URL_MAX_LENGTH))
    # Incremented whenever what is compared changes: the URL or the extraction
    # settings. Only observations with the current revision are compared, so
    # such an edit always starts a new baseline. (The name is from V1, when only
    # the URL could change; it is kept for API compatibility.)
    url_revision: Mapped[int] = mapped_column(Integer, default=1)
    extraction_mode: Mapped[ExtractionMode] = mapped_column(
        String(30),
        default=ExtractionMode.HTML_FULL_PAGE,
        server_default=ExtractionMode.HTML_FULL_PAGE.value,
    )
    extraction_expression: Mapped[str | None] = mapped_column(String(EXPRESSION_MAX_LENGTH))
    check_interval_seconds: Mapped[int] = mapped_column(Integer)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    # Last change made by the user (set explicitly by the monitor service;
    # checks update the last_* fields below, not this one).
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    # Source of truth for scheduling (persisted, survives restarts).
    next_check_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_attempt_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_success_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_status: Mapped[MonitorStatus] = mapped_column(String(20), default=MonitorStatus.PENDING)
    last_error: Mapped[str | None] = mapped_column(String(ERROR_MESSAGE_MAX_LENGTH))
    # Retries (V2) of the current scheduled check after temporary failures:
    # 0 = none. ``next_check_at`` then holds the retry time (see checks.py).
    retry_attempt: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # Conditional requests (V2): validators the last successful response sent,
    # and the exact URL that sent them (they are only ever sent back there).
    http_etag: Mapped[str | None] = mapped_column(String(VALIDATOR_MAX_LENGTH))
    http_last_modified: Mapped[str | None] = mapped_column(String(VALIDATOR_MAX_LENGTH))
    http_validators_url: Mapped[str | None] = mapped_column(String(URL_MAX_LENGTH))

    comparison_configs: Mapped[list[ComparisonConfig]] = relationship(
        back_populates="monitor", cascade="all, delete-orphan", passive_deletes=True
    )
    check_runs: Mapped[list[CheckRun]] = relationship(
        back_populates="monitor", cascade="all, delete-orphan", passive_deletes=True
    )
    observations: Mapped[list[Observation]] = relationship(
        back_populates="monitor", cascade="all, delete-orphan", passive_deletes=True
    )
    change_events: Mapped[list[ChangeEvent]] = relationship(
        back_populates="monitor", cascade="all, delete-orphan", passive_deletes=True
    )


def _json_of_type(column: str, json_type: str) -> str:
    # CASE, not AND: SQLite doesn't promise to skip json_type() on invalid JSON
    # (where it raises an error instead of failing the check).
    return f"CASE WHEN json_valid({column}) THEN json_type({column}) = '{json_type}' ELSE 0 END"


class ComparisonConfig(Base):
    """One version of a monitor's comparison settings (V3): what is watched and
    how it is compared. Rows are never changed: editing the settings adds the
    next version, so every saved text keeps pointing to the exact settings
    that produced it (see services/comparison_configs.py).

    The newest version is the monitor's current one. Its extraction settings
    are the same as the monitor's own ``extraction_mode``/``extraction_expression``
    (kept there for the V2 API).
    """

    __tablename__ = "comparison_configs"
    __table_args__ = (
        UniqueConstraint("monitor_id", "version"),
        # Lets observations reference (monitor_id, id): a version can only be
        # used by its own monitor's observations.
        UniqueConstraint("monitor_id", "id"),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint(_json_of_type("ignore_rules", "array"), name="ignore_rules_is_list"),
        CheckConstraint(_json_of_type("normalization", "object"), name="normalization_is_object"),
        *_extraction_constraints(),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    monitor_id: Mapped[int] = mapped_column(ForeignKey("monitors.id", ondelete="CASCADE"))
    version: Mapped[int] = mapped_column(Integer)  # 1, 2, 3... per monitor
    extraction_mode: Mapped[ExtractionMode] = mapped_column(String(30))
    extraction_expression: Mapped[str | None] = mapped_column(String(EXPRESSION_MAX_LENGTH))
    # Parts of the watched content left out of the comparison (V3 milestone 2);
    # empty: nothing is ignored.
    ignore_rules: Mapped[list[dict[str, str]]] = mapped_column(
        JSON, default=list, server_default="[]"
    )
    # Optional comparison options on top of the standard normalization (V3
    # milestone 3); empty: none, the text is compared as extracted.
    normalization: Mapped[dict[str, object]] = mapped_column(
        JSON, default=dict, server_default="{}"
    )
    # When these settings started being used.
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    monitor: Mapped[Monitor] = relationship(back_populates="comparison_configs")


class Observation(Base):
    __tablename__ = "observations"
    __table_args__ = (
        # Lets change_events reference (monitor_id, id) so both observations in
        # a change are guaranteed by the database to belong to the same monitor.
        UniqueConstraint("monitor_id", "id"),
        ForeignKeyConstraint(
            ["monitor_id", "config_id"],
            ["comparison_configs.monitor_id", "comparison_configs.id"],
            ondelete="CASCADE",
            name="fk_observations_comparison_config",
        ),
        CheckConstraint(
            f"ignored_counts IS NULL OR ({_json_of_type('ignored_counts', 'array')})",
            name="ignored_counts_is_list",
        ),
        *_extraction_constraints(),
        Index("ix_observations_latest", "monitor_id", "url_revision", "fetched_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    monitor_id: Mapped[int] = mapped_column(ForeignKey("monitors.id", ondelete="CASCADE"))
    url_revision: Mapped[int] = mapped_column(Integer)
    fetched_at: Mapped[datetime] = mapped_column(UTCDateTime)
    requested_url: Mapped[str] = mapped_column(String(URL_MAX_LENGTH))
    final_url: Mapped[str] = mapped_column(String(URL_MAX_LENGTH))
    http_status_code: Mapped[int] = mapped_column(Integer)
    content_type: Mapped[str | None] = mapped_column(String(200))
    extracted_text: Mapped[str] = mapped_column(Text)
    # True if the page had more text than the configured limit and only the
    # first part was stored (changes after that point are not detected).
    text_truncated: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    content_hash: Mapped[str] = mapped_column(String(64))  # SHA-256 hex digest
    response_bytes: Mapped[int | None] = mapped_column(Integer)
    extractor_version: Mapped[str | None] = mapped_column(String(20))
    # Snapshot of the monitor's extraction settings that produced this text, so
    # history stays explainable after the settings change. V1 observations were
    # all made from the full page (the migration's default says so).
    extraction_mode: Mapped[ExtractionMode] = mapped_column(
        String(30),
        default=ExtractionMode.HTML_FULL_PAGE,
        server_default=ExtractionMode.HTML_FULL_PAGE.value,
    )
    extraction_expression: Mapped[str | None] = mapped_column(String(EXPRESSION_MAX_LENGTH))
    # Elements/values the expression matched; NULL for full-page/full-JSON modes.
    match_count: Mapped[int | None] = mapped_column(Integer)
    # V3: the settings version that produced this text (its mode and
    # expression are the snapshot above).
    config_id: Mapped[int] = mapped_column(Integer)
    # V3: what was compared, when it differs from ``extracted_text`` (for
    # example after ignore rules). NULL: the extracted text itself was
    # compared, as for every V1/V2 version. ``content_hash`` is the hash of
    # the compared text.
    comparison_text: Mapped[str | None] = mapped_column(Text)
    # V3: the rules that turned the extracted text into the compared text
    # (``text-1``, ``json-1``: see services/comparison.py). Versions made by
    # different rules are never compared with each other.
    comparison_format: Mapped[str] = mapped_column(String(20))
    # V3: for each ignore rule of its settings version (same order), how many
    # elements/values it removed from this text. NULL: the version has no rules.
    ignored_counts: Mapped[list[int] | None] = mapped_column(JSON(none_as_null=True))

    monitor: Mapped[Monitor] = relationship(back_populates="observations")
    config: Mapped[ComparisonConfig] = relationship(
        foreign_keys=[config_id],
        primaryjoin="Observation.config_id == ComparisonConfig.id",
        viewonly=True,
        lazy="joined",
    )

    @property
    def compared_text(self) -> str:
        """The text that was compared (and hashed) for this version."""
        return self.extracted_text if self.comparison_text is None else self.comparison_text


class CheckRun(Base):
    __tablename__ = "check_runs"
    __table_args__ = (
        CheckConstraint(_in_values("status", CheckRunStatus), name="status_valid"),
        CheckConstraint("attempt >= 1", name="attempt_positive"),
        Index("ix_check_runs_history", "monitor_id", "started_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    monitor_id: Mapped[int] = mapped_column(ForeignKey("monitors.id", ondelete="CASCADE"))
    started_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    status: Mapped[CheckRunStatus] = mapped_column(String(20), default=CheckRunStatus.RUNNING)
    http_status_code: Mapped[int | None] = mapped_column(Integer)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    error_code: Mapped[str | None] = mapped_column(String(50))
    error_message: Mapped[str | None] = mapped_column(String(ERROR_MESSAGE_MAX_LENGTH))
    observation_id: Mapped[int | None] = mapped_column(
        ForeignKey("observations.id", ondelete="SET NULL")
    )
    # V2 reliability. ``attempt``: 1 for a scheduled check, 2 and 3 for its
    # retries. ``not_modified``: the website answered 304 to a conditional
    # request. ``retry_after_seconds``: the delay the website asked for (429/503).
    # ``retry_at``: when this failed attempt is retried (NULL: not retried).
    attempt: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    not_modified: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    retry_after_seconds: Mapped[int | None] = mapped_column(Integer)
    retry_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    monitor: Mapped[Monitor] = relationship(back_populates="check_runs")
    observation: Mapped[Observation | None] = relationship()


class ChangeEvent(Base):
    __tablename__ = "change_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["monitor_id", "previous_observation_id"],
            ["observations.monitor_id", "observations.id"],
            ondelete="CASCADE",
            name="fk_change_events_previous_observation",
        ),
        ForeignKeyConstraint(
            ["monitor_id", "current_observation_id"],
            ["observations.monitor_id", "observations.id"],
            ondelete="CASCADE",
            name="fk_change_events_current_observation",
        ),
        UniqueConstraint("current_observation_id"),
        CheckConstraint(
            "previous_observation_id <> current_observation_id", name="distinct_observations"
        ),
        CheckConstraint(_in_values("diff_format", DiffFormat), name="diff_format_valid"),
        # A structural JSON diff and its counts exist exactly for "json-1".
        CheckConstraint(_JSON_DIFF_PRESENT, name="json_diff_matches_format"),
        CheckConstraint(
            f"json_diff IS NULL OR ({_json_of_type('json_diff', 'object')})",
            name="json_diff_is_object",
        ),
        Index("ix_change_events_history", "monitor_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    monitor_id: Mapped[int] = mapped_column(ForeignKey("monitors.id", ondelete="CASCADE"))
    previous_observation_id: Mapped[int] = mapped_column(Integer)
    current_observation_id: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    diff_text: Mapped[str] = mapped_column(Text)
    diff_truncated: Mapped[bool] = mapped_column(Boolean, default=False)
    # True if the change was too large to compare line by line, so the diff
    # shows the changed block as replaced as a whole (see services/diff.py).
    diff_approximate: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    added_lines: Mapped[int] = mapped_column(Integer, default=0)
    removed_lines: Mapped[int] = mapped_column(Integer, default=0)
    # V3: which diffs the event has (services/json_diff.py). "unified-1": the
    # line diff only (every V1/V2 event). "json-1": also a structural JSON
    # diff, ``{"changes": [{"op", "path", "old", "new"}, ...], "truncated",
    # "approximate"}``, and its counts of changed/added/removed paths.
    diff_format: Mapped[DiffFormat] = mapped_column(
        String(20), default=DiffFormat.UNIFIED_1, server_default=DiffFormat.UNIFIED_1.value
    )
    json_diff: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    paths_added: Mapped[int | None] = mapped_column(Integer)
    paths_removed: Mapped[int | None] = mapped_column(Integer)
    paths_changed: Mapped[int | None] = mapped_column(Integer)

    monitor: Mapped[Monitor] = relationship(back_populates="change_events")
    previous_observation: Mapped[Observation] = relationship(
        foreign_keys=[previous_observation_id],
        primaryjoin="ChangeEvent.previous_observation_id == Observation.id",
        viewonly=True,
    )
    current_observation: Mapped[Observation] = relationship(
        foreign_keys=[current_observation_id],
        primaryjoin="ChangeEvent.current_observation_id == Observation.id",
        viewonly=True,
    )
