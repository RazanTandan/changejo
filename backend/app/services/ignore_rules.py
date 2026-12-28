"""Ignore rules (V3): parts of the watched content left out of the comparison.

A rule is a CSS selector or an XPath (HTML monitors) or a JSONPath (JSON
monitors). The watched part is chosen first (whole page or the selection);
rules then remove what they match **inside** it, so a rule can never widen
what is watched. Rules are evaluated on the whole response, and only their
matches inside the watched part count and are removed.

- HTML: a rule must match elements; each matched element and everything in
  it is left out of the compared text. An XPath rule that gives text,
  attributes or a number is refused when it runs (``invalid_expression``).
- JSON: each matched value is removed from its object or array (the parent
  stays, even if left empty), or, if a rule matches a watched value itself,
  that whole value.

Rules are independent: each one's count is what it alone matched, and what is
removed is the union of all matches (order does not matter). A rule matching
nothing is allowed (the preview warns): content comes and goes. If the rules
leave nothing to compare, a check fails with ``all_content_ignored`` rather
than saving an empty text.

Rules are stored with the monitor's settings version
(``comparison_configs.ignore_rules``); changing them starts a new baseline.
Their syntax is checked when they are saved, like V2 expressions.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from app.db.models import ExtractionMode
from app.services.errors import ValidationFailedError
from app.services.extraction_config import JSON_MODES, InvalidExpressionError
from app.services.extraction_errors import ExtractionError
from app.services.json_content import compile_jsonpath
from app.services.selection import compile_css, compile_xpath

RuleKind = Literal["css", "xpath", "jsonpath"]
HTML_KINDS: frozenset[str] = frozenset({"css", "xpath"})
JSON_KINDS: frozenset[str] = frozenset({"jsonpath"})
MAX_RULES = 20

KIND_LABELS: dict[str, str] = {"css": "CSS selector", "xpath": "XPath", "jsonpath": "JSONPath"}


@dataclass(frozen=True)
class IgnoreRule:
    kind: RuleKind
    expression: str


Rules = tuple[IgnoreRule, ...]


def rules_from_json(data: Iterable[dict[str, Any]]) -> Rules:
    """Rules as stored in ``comparison_configs.ignore_rules``."""
    return tuple(IgnoreRule(item["kind"], item["expression"]) for item in data)


def rules_to_json(rules: Rules) -> list[dict[str, str]]:
    return [{"kind": rule.kind, "expression": rule.expression} for rule in rules]


def validate_rules(mode: ExtractionMode, rules: Sequence[IgnoreRule]) -> Rules:
    """Check ``rules`` for a monitor watching with ``mode`` (fast, static).

    Raises ``ValidationFailedError`` (``InvalidExpressionError`` for syntax).
    """
    if len(rules) > MAX_RULES:
        raise ValidationFailedError(f"A monitor can have at most {MAX_RULES} ignore rules")
    allowed = JSON_KINDS if mode in JSON_MODES else HTML_KINDS
    seen: set[IgnoreRule] = set()
    for number, rule in enumerate(rules, start=1):
        if rule.kind not in allowed:
            watched = "JSON" if mode in JSON_MODES else "HTML pages"
            raise ValidationFailedError(
                f"Ignore rule {number} is a {KIND_LABELS.get(rule.kind, rule.kind)}, which "
                f"does not work on {watched}; remove it or use a "
                f"{' or '.join(KIND_LABELS[k] for k in sorted(allowed))}"
            )
        if rule in seen:
            raise ValidationFailedError(f"Ignore rule {number} is the same as an earlier rule")
        seen.add(rule)
        try:
            compile_rule(rule)
        except ExtractionError as exc:
            raise InvalidExpressionError(f"Ignore rule {number}: {exc.message}") from None
    return tuple(rules)


def compile_rule(rule: IgnoreRule) -> object:
    """The compiled expression; raises ``ExtractionError`` (invalid_expression)."""
    if rule.kind == "css":
        return compile_css(rule.expression)
    if rule.kind == "xpath":
        return compile_xpath(rule.expression)
    return compile_jsonpath(rule.expression)
