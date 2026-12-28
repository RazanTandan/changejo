import { describe, expect, it } from "vitest";

import {
  MAX_WORD_LINE_CHARS,
  MAX_WORD_TOKENS,
  parseDiff,
  summaryParts,
  tokenize,
  TRUNCATION_NOTICE,
  wordDiff,
  wordHighlights,
  type WordPart,
} from "@/lib/diff";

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

const changed = (parts: WordPart[]) => parts.filter((p) => p.changed).map((p) => p.text);
const joined = (parts: WordPart[]) => parts.map((p) => p.text).join("");

describe("tokenize", () => {
  it("splits words, spaces and punctuation, in any script", () => {
    expect(tokenize("Price: 1,299 €  now")).toEqual([
      "Price",
      ":",
      " ",
      "1",
      ",",
      "299",
      " ",
      "€",
      "  ",
      "now",
    ]);
    expect(tokenize("नमस्ते दुनिया")).toEqual(["नमस्ते", " ", "दुनिया"]);
    expect(tokenize("")).toEqual([]);
  });
});

describe("wordDiff", () => {
  it("marks only the words that differ, keeping the whole text", () => {
    const result = wordDiff("Price: 10 EUR today", "Price: 12 EUR tomorrow");
    expect(result).not.toBeNull();
    expect(changed(result!.previous)).toEqual(["10", "today"]);
    expect(changed(result!.current)).toEqual(["12", "tomorrow"]);
    expect(joined(result!.previous)).toBe("Price: 10 EUR today");
    expect(joined(result!.current)).toBe("Price: 12 EUR tomorrow");
  });

  it("merges neighbouring parts of the same kind", () => {
    const result = wordDiff("a b c", "a x y");
    expect(result!.current).toEqual([
      { text: "a ", changed: false },
      { text: "x", changed: true },
      { text: " ", changed: false },
      { text: "y", changed: true },
    ]);
  });

  it("gives nothing for lines without a shared word", () => {
    expect(wordDiff("alpha beta", "gamma delta")).toBeNull();
    expect(wordDiff("", "new")).toBeNull();
  });

  it("gives nothing for lines over the bounds", () => {
    const long = "x ".repeat(MAX_WORD_LINE_CHARS / 2 + 1);
    expect(wordDiff(long, long + "y")).toBeNull();
    const many = Array.from({ length: MAX_WORD_TOKENS }, (_, i) => `w${i}`).join(" ");
    expect(many.length).toBeLessThanOrEqual(MAX_WORD_LINE_CHARS);
    expect(wordDiff(many, many + " end")).toBeNull();
    const fits = Array.from({ length: MAX_WORD_TOKENS / 2 - 1 }, (_, i) => `w${i}`).join(" ");
    expect(wordDiff(fits, fits.replace("w0", "v0"))).not.toBeNull();
  });
});

describe("wordHighlights", () => {
  it("pairs removed lines with the added lines that follow", () => {
    const lines = parseDiff(
      "--- previous\n+++ current\n@@ -1,4 +1,3 @@\n same\n-one cat\n-two cats\n-three cats\n+one dog\n+two dogs\n same",
    ).filter((line) => line.kind !== "header");
    const words = wordHighlights(lines);
    expect([...words.keys()].sort()).toEqual([2, 3, 5, 6]);
    expect(changed(words.get(2)!)).toEqual(["cat"]);
    expect(changed(words.get(5)!)).toEqual(["dog"]);
    expect(changed(words.get(6)!)).toEqual(["dogs"]);
  });

  it("leaves lone added or removed lines alone", () => {
    const lines = parseDiff(
      "--- previous\n+++ current\n@@ -1 +1,2 @@\n same line\n+new line",
    ).filter((line) => line.kind !== "header");
    expect(wordHighlights(lines).size).toBe(0);
  });
});

describe("summaryParts", () => {
  const base = {
    added_lines: 3,
    removed_lines: 1,
    diff_format: "unified-1",
    paths_added: null,
    paths_removed: null,
    paths_changed: null,
  };

  it("counts lines, and values for JSON", () => {
    expect(summaryParts(base)).toEqual(["3 lines added, 1 removed"]);
    expect(summaryParts({ ...base, added_lines: 1 })).toEqual(["1 line added, 1 removed"]);
    expect(
      summaryParts({
        ...base,
        diff_format: "json-1",
        paths_added: 1,
        paths_removed: 0,
        paths_changed: 2500,
      }),
    ).toEqual(["3 lines added, 1 removed", "2,500 values changed, 1 added, 0 removed"]);
  });
});
