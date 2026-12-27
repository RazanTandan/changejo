"""Response shapes for check, observation, and change history.

Page text and diffs are untrusted content from websites: clients must display
them as plain text, never as HTML.
"""

from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.db.models import CheckRunStatus, ExtractionMode


class Page[T](BaseModel):
    items: list[T]
    total: int
    limit: int
    offset: int


class CheckRunOut(BaseModel):
    """One check attempt. ``observation_id`` is the text this check created
    (baseline/changed) or confirmed (unchanged); null for failed checks."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    monitor_id: int
    started_at: datetime
    finished_at: datetime | None
    status: CheckRunStatus
    http_status_code: int | None
    duration_ms: int | None
    error_code: str | None
    error_message: str | None
    observation_id: int | None


class ObservationSummary(BaseModel):
    """A successfully fetched version of the page (without its text)."""

    id: int
    monitor_id: int
    url_revision: int
    fetched_at: datetime
    requested_url: str
    final_url: str
    http_status_code: int
    content_type: str | None
    content_hash: str
    text_length: int
    text_truncated: bool
    response_bytes: int | None
    extractor_version: str | None
    # The extraction settings that produced this version's text.
    extraction_mode: ExtractionMode
    extraction_expression: str | None
    match_count: int | None


class ObservationOut(ObservationSummary):
    extracted_text: str


class ChangeSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    monitor_id: int
    created_at: datetime
    previous_observation_id: int
    current_observation_id: int
    added_lines: int
    removed_lines: int
    diff_truncated: bool
    diff_approximate: bool


class ChangeDetail(ChangeSummary):
    """A change with its unified diff and both full versions of the text."""

    monitor_name: str
    monitor_url: str
    diff_text: str
    previous_observation: ObservationOut
    current_observation: ObservationOut
