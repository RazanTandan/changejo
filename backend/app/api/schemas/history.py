"""Response shapes for check, observation, and change history.

Page text and diffs are untrusted content from websites: clients must display
them as plain text, never as HTML.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, computed_field

from app.api.schemas.monitors import IgnoreRuleOut, IgnoreRuleResult
from app.db.models import CheckRunStatus, DiffFormat, ExtractionMode
from app.services.history import BaselineReason
from app.services.retry_policy import FailureCategory, failure_category, is_temporary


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
    # V2 reliability: attempt 1 is the scheduled check, 2 and 3 its retries;
    # ``not_modified``: the website answered 304 (nothing changed, nothing
    # downloaded); ``retry_after_seconds``: the delay the website asked for;
    # ``retry_at``: when this failed attempt is retried (null: not retried).
    attempt: int
    not_modified: bool
    retry_after_seconds: int | None
    retry_at: datetime | None
    # V3: the settings version of the text this check saved or confirmed
    # (null without a text), and for a baseline why nothing was compared:
    # "first_check", "new_url", "new_settings" or "new_text_rules" (an update
    # of ChangeJo changed how the text is made).
    settings_version: int | None = None
    baseline_reason: BaselineReason | None = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def failure_category(self) -> FailureCategory | None:
        """The kind of failure, for display (null when the check succeeded)."""
        return failure_category(self.error_code, self.http_status_code)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def temporary_failure(self) -> bool | None:
        """Whether the failure is the kind that is retried (null: no failure)."""
        if self.error_code is None:
            return None
        return is_temporary(self.error_code, self.http_status_code)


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
    # V3: the monitor's settings version (1, 2, 3...) that produced this text,
    # and the rules that made the compared text (``text-1``, ``json-1``).
    settings_version: int
    comparison_format: str


class ObservationOut(ObservationSummary):
    extracted_text: str
    # What was compared, when it differs from ``extracted_text`` (V3 ignore
    # rules and options); null: the extracted text itself was compared.
    comparison_text: str | None
    # The settings version's ignore rules and what each removed from this text.
    ignore_rules: list[IgnoreRuleResult]
    # Letter case was ignored: the compared text is in lower case.
    ignore_case: bool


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
    # V3: "unified-1" (line diff only, every V1/V2 change) or "json-1" (also a
    # structural JSON diff); then the counts of changed paths, else null.
    diff_format: DiffFormat
    paths_added: int | None
    paths_removed: int | None
    paths_changed: int | None


class JsonChangeOut(BaseModel):
    """One structural change. Values are canonical JSON text (possibly cut,
    ending in "…"); untrusted: show as plain text."""

    op: Literal["changed", "added", "removed"]
    path: str
    old: str | None
    new: str | None


class JsonDiffOut(BaseModel):
    changes: list[JsonChangeOut]  # at most 200, in document order
    truncated: bool  # more changes than listed (the counts cover all)
    approximate: bool  # an array was too large to match element by element


class ChangeDetail(ChangeSummary):
    """A change with its unified diff, its structural JSON diff (JSON
    monitors) and both full versions of the text."""

    monitor_name: str
    monitor_url: str
    diff_text: str
    json_diff: JsonDiffOut | None
    previous_observation: ObservationOut
    current_observation: ObservationOut


class SettingsVersionOut(BaseModel):
    """One version of a monitor's comparison settings (V3). Versions never
    change; the highest is the monitor's current one."""

    version: int
    created_at: datetime
    extraction_mode: ExtractionMode
    extraction_expression: str | None
    ignore_rules: list[IgnoreRuleOut]
    ignore_case: bool
    saved_versions: int  # saved texts made with these settings
