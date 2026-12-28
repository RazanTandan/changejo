"""Request and response shapes for the monitor API."""

import unicodedata
from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from app.db.models import (
    EXPRESSION_MAX_LENGTH,
    NAME_MAX_LENGTH,
    URL_MAX_LENGTH,
    ExtractionMode,
    MonitorStatus,
)
from app.services.ignore_rules import MAX_RULES, IgnoreRule


def _has_control_characters(value: str) -> bool:
    # Invisible characters such as NUL, newline, and tab (Unicode "Cc").
    return any(unicodedata.category(ch) == "Cc" for ch in value)


def _no_control_characters(value: str) -> str:
    if _has_control_characters(value):
        raise ValueError("Name must not contain control characters such as newlines or tabs")
    return value


def _expression_without_control_characters(value: str) -> str:
    if _has_control_characters(value):
        raise ValueError("Expression must be one line, without control characters such as tabs")
    return value


# Whitespace is trimmed before the length checks run.
MonitorName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=NAME_MAX_LENGTH),
    AfterValidator(_no_control_characters),
]
# Detailed URL rules live in app/services/url_policy.py; this is only a size cap.
MonitorUrl = Annotated[str, StringConstraints(min_length=1, max_length=URL_MAX_LENGTH)]
# Configured min/max bounds are enforced in the service; these are hard limits.
IntervalSeconds = Annotated[int, Field(ge=1, le=10 * 365 * 24 * 3600)]
# CSS selector, XPath, or JSONPath; which modes need one is checked in the
# service (services/extraction_config.py), its syntax by the mode's parser.
ExtractionExpression = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=EXPRESSION_MAX_LENGTH),
    AfterValidator(_expression_without_control_characters),
]


class IgnoreRuleIn(BaseModel):
    """A part of the watched content to leave out of the comparison (V3):
    ``css`` or ``xpath`` for HTML monitors, ``jsonpath`` for JSON monitors."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["css", "xpath", "jsonpath"]
    expression: ExtractionExpression

    def to_rule(self) -> IgnoreRule:
        return IgnoreRule(self.kind, self.expression)


IgnoreRules = Annotated[list[IgnoreRuleIn], Field(max_length=MAX_RULES)]


def to_rules(rules: list[IgnoreRuleIn] | None) -> list[IgnoreRule] | None:
    return None if rules is None else [rule.to_rule() for rule in rules]


class IgnoreRuleOut(BaseModel):
    kind: Literal["css", "xpath", "jsonpath"]
    expression: str


class IgnoreRuleResult(IgnoreRuleOut):
    # Elements/values this rule removed inside the watched part.
    match_count: int


class MonitorCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: MonitorName
    url: MonitorUrl
    check_interval_seconds: IntervalSeconds
    extraction_mode: ExtractionMode = ExtractionMode.HTML_FULL_PAGE
    extraction_expression: ExtractionExpression | None = None
    ignore_rules: IgnoreRules = []
    # V3: compare without letter case ("Sold out" = "SOLD OUT"). Web pages
    # only; changing it starts a new baseline.
    ignore_case: bool = False


class MonitorUpdate(BaseModel):
    """Every field is optional; only the fields you send are changed.

    Changing ``url``, the extraction settings, ``ignore_rules`` or
    ``ignore_case`` starts a new baseline: the next successful check is not compared with the old
    text. Changing ``extraction_mode`` to the whole page clears the
    expression. ``ignore_rules`` replaces the whole list (``[]`` removes all).
    """

    model_config = ConfigDict(extra="forbid")

    name: MonitorName | None = None
    url: MonitorUrl | None = None
    check_interval_seconds: IntervalSeconds | None = None
    extraction_mode: ExtractionMode | None = None
    extraction_expression: ExtractionExpression | None = None
    ignore_rules: IgnoreRules | None = None
    ignore_case: bool | None = None

    @model_validator(mode="after")
    def _reject_explicit_null(self) -> Self:
        # Omitting a field means "keep it"; sending null is a mistake, not a reset.
        for field in self.model_fields_set:
            if getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self


class PreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: MonitorUrl
    extraction_mode: ExtractionMode = ExtractionMode.HTML_FULL_PAGE
    extraction_expression: ExtractionExpression | None = None
    ignore_rules: IgnoreRules = []
    ignore_case: bool = False


class PreviewResponse(BaseModel):
    """What a monitor for this URL would see right now. Nothing is saved."""

    requested_url: str
    final_url: str
    redirect_count: int
    status_code: int
    content_type: str | None
    title: str | None
    # The text shown here is capped at ``text_preview_chars``; the monitored
    # text can be longer (up to the configured extraction limit).
    text: str
    text_length: int
    text_preview_truncated: bool
    text_truncated_by_limit: bool
    content_hash: str
    extraction_mode: ExtractionMode
    extraction_expression: str | None
    # Elements/values the expression matched (0 is allowed here, with a
    # warning); None for the whole page.
    match_count: int | None
    # V3: what each ignore rule removed, and what would be compared (capped
    # like ``text``); null when it is the same as ``text`` (no rules, or
    # nothing matched).
    ignore_rules: list[IgnoreRuleResult]
    ignore_case: bool
    comparison_text: str | None
    comparison_text_length: int
    # V3: the text before the standard normalization (web pages) or the
    # response as received (JSON), capped like ``text``; null when it is the
    # same as ``text``.
    raw_text: str | None
    raw_text_length: int
    warnings: list[str]


class MonitorOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    url: str
    url_revision: int
    extraction_mode: ExtractionMode
    extraction_expression: str | None
    check_interval_seconds: int
    is_active: bool
    created_at: datetime
    updated_at: datetime
    next_check_at: datetime | None
    last_attempt_at: datetime | None
    last_success_at: datetime | None
    last_status: MonitorStatus
    last_error: str | None
    # Retries done for the current scheduled check (V2); 0 = none pending.
    # While it is above 0, ``next_check_at`` is the next retry.
    retry_attempt: int
    # V3: the current settings version, its ignore rules and options.
    settings_version: int | None
    ignore_rules: list[IgnoreRuleOut]
    ignore_case: bool


class MonitorList(BaseModel):
    items: list[MonitorOut]
    total: int
    limit: int
    offset: int
