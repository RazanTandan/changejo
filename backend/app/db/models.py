"""Database tables.

Relationships (all owned by a Monitor; deleting a Monitor deletes its history):

    Monitor 1──* CheckRun        one row per check attempt (success or failure)
    Monitor 1──* Observation     one row per *successful* fetch that produced new text
    Monitor 1──* ChangeEvent     links the previous and current Observation when text changed
    CheckRun *──1 Observation    the observation a run created (baseline/changed) or
                                 confirmed (unchanged); NULL for failed runs

Deletion is enforced by the database (ON DELETE CASCADE) as well as the ORM,
so history can never be left orphaned.
"""

import enum
from datetime import datetime

from sqlalchemy import (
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


def _in_values(column: str, enum_cls: type[enum.StrEnum]) -> str:
    values = ", ".join(f"'{member.value}'" for member in enum_cls)
    return f"{column} IN ({values})"


class Monitor(Base):
    __tablename__ = "monitors"
    __table_args__ = (
        CheckConstraint("check_interval_seconds > 0", name="interval_positive"),
        CheckConstraint(_in_values("last_status", MonitorStatus), name="last_status_valid"),
        CheckConstraint("url_revision >= 1", name="url_revision_positive"),
        # Scheduler query: active monitors whose next check is due.
        Index("ix_monitors_due", "is_active", "next_check_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(NAME_MAX_LENGTH))
    url: Mapped[str] = mapped_column(String(URL_MAX_LENGTH))
    # Incremented whenever the URL is edited. Only observations with the
    # current revision are compared, so a new URL always starts a new baseline.
    url_revision: Mapped[int] = mapped_column(Integer, default=1)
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

    check_runs: Mapped[list[CheckRun]] = relationship(
        back_populates="monitor", cascade="all, delete-orphan", passive_deletes=True
    )
    observations: Mapped[list[Observation]] = relationship(
        back_populates="monitor", cascade="all, delete-orphan", passive_deletes=True
    )
    change_events: Mapped[list[ChangeEvent]] = relationship(
        back_populates="monitor", cascade="all, delete-orphan", passive_deletes=True
    )


class Observation(Base):
    __tablename__ = "observations"
    __table_args__ = (
        # Lets change_events reference (monitor_id, id) so both observations in
        # a change are guaranteed by the database to belong to the same monitor.
        UniqueConstraint("monitor_id", "id"),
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

    monitor: Mapped[Monitor] = relationship(back_populates="observations")


class CheckRun(Base):
    __tablename__ = "check_runs"
    __table_args__ = (
        CheckConstraint(_in_values("status", CheckRunStatus), name="status_valid"),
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
