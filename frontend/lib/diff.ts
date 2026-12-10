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
