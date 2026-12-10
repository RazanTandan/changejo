import { describe, expect, it } from "vitest";

import { formatInterval, formatRelative, intervalOptions, truncateMiddle } from "@/lib/format";

describe("formatInterval", () => {
  it("uses the largest whole unit", () => {
    expect(formatInterval(300)).toBe("5 minutes");
    expect(formatInterval(3600)).toBe("1 hour");
    expect(formatInterval(7200)).toBe("2 hours");
    expect(formatInterval(86_400)).toBe("1 day");
    expect(formatInterval(604_800)).toBe("7 days");
    expect(formatInterval(301)).toBe("301 seconds");
  });
});

describe("formatRelative", () => {
  const now = Date.parse("2026-12-10T12:00:00Z");
  it("describes past and future times", () => {
    expect(formatRelative("2026-12-10T11:55:00Z", now)).toBe("5 min ago");
    expect(formatRelative("2026-12-10T14:00:00Z", now)).toBe("in 2 h");
    expect(formatRelative("2026-12-08T12:00:00Z", now)).toBe("2 d ago");
    expect(formatRelative("2026-12-10T11:59:50Z", now)).toBe("just now");
    expect(formatRelative("2026-12-10T12:00:10Z", now)).toBe("now");
  });
  it("handles missing or invalid values", () => {
    expect(formatRelative(null, now)).toBe("—");
    expect(formatRelative("not a date", now)).toBe("—");
  });
});

describe("truncateMiddle", () => {
  it("keeps short text and shortens long text to the limit", () => {
    expect(truncateMiddle("short", 10)).toBe("short");
    const long = "https://example.com/" + "a".repeat(100) + "/end";
    const result = truncateMiddle(long, 40);
    expect(result).toHaveLength(40);
    expect(result.startsWith("https://example.com/")).toBe(true);
    expect(result.endsWith("/end")).toBe(true);
  });
});

describe("intervalOptions", () => {
  it("only offers intervals within the configured limits", () => {
    const options = intervalOptions(600, 86_400);
    expect(Math.min(...options)).toBe(900);
    expect(Math.max(...options)).toBe(86_400);
  });
  it("always includes the current value, sorted", () => {
    expect(intervalOptions(300, 604_800, 4000)).toContain(4000);
    const options = intervalOptions(300, 604_800, 4000);
    expect([...options].sort((a, b) => a - b)).toEqual(options);
  });
  it("never returns an empty list", () => {
    expect(intervalOptions(301, 302)).toEqual([301]);
  });
});
