import { describe, expect, it } from "vitest";

import { olderVersionNote } from "@/components/HistoryTabs";
import {
  describeRule,
  describeWatch,
  isJson,
  needsExpression,
  ruleKinds,
  rulesFit,
  sameRules,
  watchSettings,
} from "@/lib/extraction";
import { monitor } from "@/test-utils/fakeApi";
import type { Monitor, ObservationSummary } from "@/types/api";

describe("extraction helpers", () => {
  it("knows which modes need an expression", () => {
    expect(needsExpression("html_full_page")).toBe(false);
    expect(needsExpression("html_css_selector")).toBe(true);
    expect(needsExpression("html_xpath")).toBe(true);
    expect(needsExpression("json_full")).toBe(false);
    expect(needsExpression("json_path")).toBe(true);
  });

  it("sends an expression only for modes that use one, trimmed", () => {
    expect(watchSettings("html_xpath", "  //h1 ")).toEqual({
      extraction_mode: "html_xpath",
      extraction_expression: "//h1",
    });
    expect(watchSettings("html_full_page", "#left-over")).toEqual({
      extraction_mode: "html_full_page",
    });
  });

  it("describes what is watched", () => {
    expect(describeWatch("html_full_page", null)).toBe("Whole page");
    expect(describeWatch("html_css_selector", "#price")).toBe("CSS selector: #price");
    expect(describeWatch("html_xpath", "count(//li)")).toBe("XPath: count(//li)");
    expect(describeWatch("json_full", null)).toBe("Whole JSON");
    expect(describeWatch("json_path", "$.version")).toBe("JSONPath: $.version");
  });

  it("knows which modes read JSON", () => {
    expect(isJson("json_full")).toBe(true);
    expect(isJson("json_path")).toBe(true);
    expect(isJson("html_full_page")).toBe(false);
    expect(isJson("html_css_selector")).toBe(false);
    expect(isJson("html_xpath")).toBe(false);
  });

  it("sends no expression for the whole JSON", () => {
    expect(watchSettings("json_full", "$.left-over")).toEqual({ extraction_mode: "json_full" });
    expect(watchSettings("json_path", " $.a ")).toEqual({
      extraction_mode: "json_path",
      extraction_expression: "$.a",
    });
  });
});

describe("older versions", () => {
  const current = monitor({ url_revision: 3, settings_version: 1 }) as Monitor;
  const version = (overrides: Partial<ObservationSummary>) =>
    ({
      requested_url: current.url,
      extraction_mode: "html_full_page",
      extraction_expression: null,
      ...overrides,
    }) as ObservationSummary;

  it("says why a version is not compared with the current text", () => {
    expect(olderVersionNote(version({ requested_url: "https://old.example/" }), current)).toBe(
      "previous URL",
    );
    expect(
      olderVersionNote(
        version({ extraction_mode: "html_css_selector", extraction_expression: "#a" }),
        current,
      ),
    ).toBe("different selection (CSS selector: #a)");
    expect(olderVersionNote(version({ settings_version: 0 }), current)).toBe("older settings");
    // Same URL, selection and settings: the URL was changed and back.
    expect(olderVersionNote(version({ settings_version: 1 }), current)).toBe("before a URL change");
  });
});

describe("ignore rule helpers", () => {
  const css = { kind: "css", expression: ".a" } as const;
  const jsonpath = { kind: "jsonpath", expression: "$.a" } as const;

  it("offers the rule kinds that work with each mode", () => {
    expect(ruleKinds("html_full_page")).toEqual(["css", "xpath"]);
    expect(ruleKinds("html_xpath")).toEqual(["css", "xpath"]);
    expect(ruleKinds("json_full")).toEqual(["jsonpath"]);
    expect(ruleKinds("json_path")).toEqual(["jsonpath"]);
  });

  it("knows whether rules fit a mode", () => {
    expect(rulesFit("html_css_selector", [css])).toBe(true);
    expect(rulesFit("json_full", [css])).toBe(false);
    expect(rulesFit("html_full_page", [jsonpath])).toBe(false);
    expect(rulesFit("json_full", [])).toBe(true);
  });

  it("compares rule lists in order", () => {
    expect(sameRules([css, jsonpath], [css, jsonpath])).toBe(true);
    expect(sameRules([css, jsonpath], [jsonpath, css])).toBe(false);
    expect(sameRules([css], [{ kind: "xpath", expression: ".a" }])).toBe(false);
    expect(sameRules([css], [])).toBe(false);
    expect(describeRule(css)).toBe("CSS selector: .a");
  });
});
