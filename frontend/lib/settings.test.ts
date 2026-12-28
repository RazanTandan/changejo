import { describe, expect, it } from "vitest";

import { baselineReason, describeSettings } from "@/lib/settings";
import type { CheckRun } from "@/types/api";

const run = (overrides: Partial<CheckRun>) => ({ settings_version: 2, ...overrides }) as CheckRun;

describe("baselineReason", () => {
  it("says why a check started a new baseline", () => {
    expect(baselineReason(run({ baseline_reason: "first_check" }))).toBe("first check");
    expect(baselineReason(run({ baseline_reason: "new_url" }))).toBe("new URL");
    expect(baselineReason(run({ baseline_reason: "new_settings" }))).toBe(
      "new settings (version 2)",
    );
    expect(baselineReason(run({ baseline_reason: "new_settings", settings_version: null }))).toBe(
      "new settings",
    );
    expect(baselineReason(run({ baseline_reason: "new_text_rules" }))).toBe(
      "an update of ChangeJo changed how the text is made",
    );
    expect(baselineReason(run({ baseline_reason: null }))).toBeNull();
  });
});

describe("describeSettings", () => {
  it("summarizes what is watched and compared", () => {
    const base = {
      extraction_mode: "html_full_page" as const,
      extraction_expression: null,
      ignore_rules: [],
      ignore_case: false,
    };
    expect(describeSettings(base)).toBe("Whole page · no ignore rules");
    expect(
      describeSettings({
        ...base,
        extraction_mode: "html_css_selector",
        extraction_expression: "#price",
        ignore_rules: [{ kind: "css", expression: ".date" }],
        ignore_case: true,
      }),
    ).toBe("CSS selector: #price · 1 ignore rule · letter case ignored");
    expect(
      describeSettings({
        ...base,
        ignore_rules: [
          { kind: "css", expression: ".a" },
          { kind: "css", expression: ".b" },
        ],
      }),
    ).toBe("Whole page · 2 ignore rules");
  });
});
