import { describe, expect, it } from "vitest";

import { olderVersionNote } from "@/components/HistoryTabs";
import { describeWatch, needsExpression, watchSettings } from "@/lib/extraction";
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
  });
});

describe("older versions", () => {
  const current = monitor({ url_revision: 3 }) as Monitor;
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
    expect(olderVersionNote(version({}), current)).toBe("before a settings change");
  });
});
