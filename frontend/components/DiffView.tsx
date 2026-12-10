"use client";

// Unified diff shown line by line. Every line is rendered as React text, so
// page content can never become HTML. Added/removed lines carry a visible
// "+"/"−" marker and a screen-reader label, not just a color.

import { parseDiff, type DiffLineKind } from "@/lib/diff";

const MARKER: Record<DiffLineKind, string> = {
  header: "",
  hunk: "",
  added: "+",
  removed: "−",
  context: " ",
  notice: "",
};

const SR_LABEL: Partial<Record<DiffLineKind, string>> = {
  added: "Added: ",
  removed: "Removed: ",
};

export function DiffView({ diff }: { diff: string }) {
  const lines = parseDiff(diff).filter((line) => line.kind !== "header");
  if (lines.length === 0) return <p className="muted">No differences.</p>;
  return (
    <div className="diff" role="region" aria-label="Changes between versions" tabIndex={0}>
      {lines.map((line, index) => (
        <div key={index} className={`diff-line diff-${line.kind}`}>
          <span className="diff-marker" aria-hidden="true">
            {MARKER[line.kind]}
          </span>
          {SR_LABEL[line.kind] && <span className="sr-only">{SR_LABEL[line.kind]}</span>}
          <span className="diff-text">
            {line.kind === "hunk" ? "⋯" : line.text === "" ? " " : line.text}
          </span>
        </div>
      ))}
    </div>
  );
}
