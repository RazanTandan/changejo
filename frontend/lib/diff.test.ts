import { describe, expect, it } from "vitest";

import { parseDiff, TRUNCATION_NOTICE } from "@/lib/diff";

describe("parseDiff", () => {
  it("classifies each line", () => {
    const diff = [
      "--- previous",
      "+++ current",
      "@@ -1,2 +1,2 @@",
      "-Version 1.0",
      "+Version 1.1",
      " Stable",
    ].join("\n");
    expect(parseDiff(diff)).toEqual([
      { kind: "header", text: "--- previous" },
      { kind: "header", text: "+++ current" },
      { kind: "hunk", text: "@@ -1,2 +1,2 @@" },
      { kind: "removed", text: "Version 1.0" },
      { kind: "added", text: "Version 1.1" },
      { kind: "context", text: "Stable" },
    ]);
  });

  it("treats page lines that look like headers as changes, not headers", () => {
    const diff = "--- previous\n+++ current\n@@ -1 +1,2 @@\n x\n+++ plus plus\n--- minus";
    const kinds = parseDiff(diff).map((line) => line.kind);
    expect(kinds).toEqual(["header", "header", "hunk", "context", "added", "removed"]);
    expect(parseDiff(diff)[4].text).toBe("++ plus plus");
  });

  it("recognizes the truncation notice and empty diffs", () => {
    const diff = `--- previous\n+++ current\n@@ -1 +1 @@\n-a\n${TRUNCATION_NOTICE}`;
    expect(parseDiff(diff).at(-1)).toEqual({ kind: "notice", text: TRUNCATION_NOTICE });
    expect(parseDiff("")).toEqual([]);
  });
});
