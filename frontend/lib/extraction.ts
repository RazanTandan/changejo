// What a monitor watches: labels, examples and short descriptions for the
// extraction modes (backend: app/services/extraction_config.py).

import type { ExtractionMode, IgnoreRule, IgnoreRuleKind } from "@/types/api";

export const MODE_LABELS: Record<ExtractionMode, string> = {
  html_full_page: "Whole page",
  html_css_selector: "Part of the page (CSS selector)",
  html_xpath: "Part of the page (XPath)",
  json_full: "Whole JSON",
  json_path: "JSON values (JSONPath)",
};

const EXPRESSION_MODES: ReadonlySet<ExtractionMode> = new Set([
  "html_css_selector",
  "html_xpath",
  "json_path",
]);

export function needsExpression(mode: ExtractionMode): boolean {
  return EXPRESSION_MODES.has(mode);
}

/** Modes that read a JSON response instead of an HTML page. */
export function isJson(mode: ExtractionMode): boolean {
  return mode === "json_full" || mode === "json_path";
}

/** The name of the expression a mode uses, as shown in labels and messages. */
export function expressionName(mode: ExtractionMode): string {
  switch (mode) {
    case "html_css_selector":
      return "CSS selector";
    case "html_xpath":
      return "XPath";
    case "json_path":
      return "JSONPath";
    default:
      return "Expression";
  }
}

export const EXAMPLES: Partial<Record<ExtractionMode, { expression: string; meaning: string }[]>> =
  {
    html_css_selector: [
      { expression: "#price", meaning: "the element with id “price”" },
      { expression: ".release-notes", meaning: "elements with the class “release-notes”" },
      { expression: "main h2, main p", meaning: "headings and paragraphs inside <main>" },
    ],
    html_xpath: [
      { expression: "//main//h2", meaning: "every <h2> inside <main>" },
      { expression: "//*[@id='price']", meaning: "the element with id “price”" },
      { expression: "count(//li)", meaning: "the number of list items" },
      { expression: "//meta[@name='version']/@content", meaning: "an attribute’s value" },
    ],
    json_path: [
      { expression: "$.version", meaning: "the “version” value at the top level" },
      { expression: "$.releases[0].tag_name", meaning: "“tag_name” of the first release" },
      { expression: "$.items[*].price", meaning: "the price of every item" },
      { expression: "$.items[?@.price < 10].name", meaning: "names of items cheaper than 10" },
    ],
  };

export interface WatchSettings {
  extraction_mode: ExtractionMode;
  extraction_expression?: string;
}

/** Settings as API request fields: no expression for modes without one. */
export function watchSettings(mode: ExtractionMode, expression: string): WatchSettings {
  return needsExpression(mode)
    ? { extraction_mode: mode, extraction_expression: expression.trim() }
    : { extraction_mode: mode };
}

/** One line describing what a monitor (or a saved version) watches. */
export function describeWatch(mode: ExtractionMode, expression: string | null): string {
  if (!needsExpression(mode) || !expression) return MODE_LABELS[mode];
  return `${expressionName(mode)}: ${expression}`;
}

// --- ignore rules (V3; backend: app/services/ignore_rules.py) -------------------

export const MAX_IGNORE_RULES = 20;

export const RULE_KIND_LABELS: Record<IgnoreRuleKind, string> = {
  css: "CSS selector",
  xpath: "XPath",
  jsonpath: "JSONPath",
};

/** The kinds of ignore rule that work with a mode: CSS/XPath on HTML, JSONPath on JSON. */
export function ruleKinds(mode: ExtractionMode): IgnoreRuleKind[] {
  return isJson(mode) ? ["jsonpath"] : ["css", "xpath"];
}

/** Whether every rule works with ``mode`` (else they must be replaced first). */
export function rulesFit(mode: ExtractionMode, rules: IgnoreRule[]): boolean {
  const kinds = ruleKinds(mode);
  return rules.every((rule) => kinds.includes(rule.kind));
}

export function describeRule(rule: IgnoreRule): string {
  return `${RULE_KIND_LABELS[rule.kind]}: ${rule.expression}`;
}

export function sameRules(a: IgnoreRule[], b: IgnoreRule[]): boolean {
  return (
    a.length === b.length &&
    a.every((rule, i) => rule.kind === b[i].kind && rule.expression === b[i].expression)
  );
}

export const RULE_EXAMPLES: Record<IgnoreRuleKind, { expression: string; meaning: string }[]> = {
  css: [
    { expression: ".timestamp", meaning: "elements with the class “timestamp”" },
    { expression: "#visitor-count", meaning: "the element with id “visitor-count”" },
    { expression: "aside, .ad", meaning: "sidebars and ads" },
  ],
  xpath: [
    { expression: "//span[@class='date']", meaning: "every <span> with the class “date”" },
    { expression: "//footer", meaning: "the page footer" },
  ],
  jsonpath: [
    { expression: "$.updated_at", meaning: "the top-level “updated_at” value" },
    { expression: "$..request_id", meaning: "every “request_id”, at any depth" },
    { expression: "$.items[*].views", meaning: "“views” of every item" },
  ],
};
