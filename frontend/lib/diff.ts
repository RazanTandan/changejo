// Split a unified diff (as produced by the backend) into typed lines for display.

export type DiffLineKind = "header" | "hunk" | "added" | "removed" | "context" | "notice";

export interface DiffLine {
  kind: DiffLineKind;
  text: string;
}

export const TRUNCATION_NOTICE = "… diff truncated: too large to display in full …";

export function parseDiff(diff: string): DiffLine[] {
  if (!diff) return [];
  return diff.split("\n").map((text, index): DiffLine => {
    // The first two lines are always the "--- previous" / "+++ current" headers;
    // after that, "+" and "-" are page lines (even "+++ something").
    if (index < 2) return { kind: "header", text };
    if (text === TRUNCATION_NOTICE) return { kind: "notice", text };
    if (text.startsWith("@@")) return { kind: "hunk", text };
    if (text.startsWith("+")) return { kind: "added", text: text.slice(1) };
    if (text.startsWith("-")) return { kind: "removed", text: text.slice(1) };
    return { kind: "context", text: text.startsWith(" ") ? text.slice(1) : text };
  });
}

// --- word highlights (V3) ------------------------------------------------------
//
// Inside a changed line pair (a removed line followed by its added line), the
// words that differ are highlighted. Computed here from the stored diff, as
// plain text parts (never HTML), with bounded work: lines longer than
// MAX_WORD_LINE_CHARS or with more than MAX_WORD_TOKENS words are shown
// without highlights, and so are pairs with nothing in common.

export const MAX_WORD_LINE_CHARS = 2_000;
export const MAX_WORD_TOKENS = 400;

export interface WordPart {
  text: string;
  changed: boolean;
}

/** Words (letters, digits, "_"), runs of spaces, and single other characters. */
export function tokenize(line: string): string[] {
  return line.match(/\s+|[\p{L}\p{N}\p{M}_]+|[^\s\p{L}\p{N}\p{M}_]/gu) ?? [];
}

/** The parts of both lines, changed or not; null when not worth highlighting. */
export function wordDiff(
  previous: string,
  current: string,
): { previous: WordPart[]; current: WordPart[] } | null {
  if (previous.length > MAX_WORD_LINE_CHARS || current.length > MAX_WORD_LINE_CHARS) return null;
  const a = tokenize(previous);
  const b = tokenize(current);
  if (a.length > MAX_WORD_TOKENS || b.length > MAX_WORD_TOKENS) return null;
  // Longest common subsequence of the tokens (at most 400 × 400 cells).
  const rows = a.length + 1;
  const cols = b.length + 1;
  const table = new Uint16Array(rows * cols);
  for (let i = a.length - 1; i >= 0; i--) {
    for (let j = b.length - 1; j >= 0; j--) {
      table[i * cols + j] =
        a[i] === b[j]
          ? table[(i + 1) * cols + j + 1] + 1
          : Math.max(table[(i + 1) * cols + j], table[i * cols + j + 1]);
    }
  }
  const keptA = new Array<boolean>(a.length).fill(false);
  const keptB = new Array<boolean>(b.length).fill(false);
  let common = 0;
  for (let i = 0, j = 0; i < a.length && j < b.length;) {
    if (a[i] === b[j]) {
      keptA[i++] = true;
      keptB[j++] = true;
      common++;
    } else if (table[(i + 1) * cols + j] >= table[i * cols + j + 1]) {
      i++;
    } else {
      j++;
    }
  }
  const sharedWords = a.filter((token, i) => keptA[i] && token.trim() !== "").length;
  if (common === 0 || sharedWords === 0) return null;
  return { previous: merge(a, keptA), current: merge(b, keptB) };
}

function merge(tokens: string[], kept: boolean[]): WordPart[] {
  const parts: WordPart[] = [];
  tokens.forEach((text, i) => {
    const changed = !kept[i];
    const last = parts[parts.length - 1];
    if (last && last.changed === changed) last.text += text;
    else parts.push({ text, changed });
  });
  return parts;
}

/** Word parts for the lines of a parsed diff, by line index: each run of
 * removed lines directly followed by added lines is paired line by line. */
export function wordHighlights(lines: DiffLine[]): Map<number, WordPart[]> {
  const parts = new Map<number, WordPart[]>();
  let i = 0;
  while (i < lines.length) {
    if (lines[i].kind !== "removed") {
      i++;
      continue;
    }
    const removedStart = i;
    while (i < lines.length && lines[i].kind === "removed") i++;
    const addedStart = i;
    while (i < lines.length && lines[i].kind === "added") i++;
    const pairs = Math.min(addedStart - removedStart, i - addedStart);
    for (let k = 0; k < pairs; k++) {
      const result = wordDiff(lines[removedStart + k].text, lines[addedStart + k].text);
      if (!result) continue;
      parts.set(removedStart + k, result.previous);
      parts.set(addedStart + k, result.current);
    }
  }
  return parts;
}

// --- deterministic summaries (V3) ----------------------------------------------

interface Counts {
  added_lines: number;
  removed_lines: number;
  diff_format: string;
  paths_added: number | null;
  paths_removed: number | null;
  paths_changed: number | null;
}

function plural(count: number, one: string, many: string): string {
  return `${count.toLocaleString("en-US")} ${count === 1 ? one : many}`;
}

/** "3 lines added, 1 removed" and, for JSON, "2 values changed, 1 added, 0 removed". */
export function summaryParts(change: Counts): string[] {
  const parts = [
    `${plural(change.added_lines, "line", "lines")} added, ${change.removed_lines.toLocaleString("en-US")} removed`,
  ];
  if (
    change.diff_format === "json-1" &&
    change.paths_changed !== null &&
    change.paths_added !== null &&
    change.paths_removed !== null
  ) {
    parts.push(
      `${plural(change.paths_changed, "value", "values")} changed, ${change.paths_added.toLocaleString("en-US")} added, ${change.paths_removed.toLocaleString("en-US")} removed`,
    );
  }
  return parts;
}
