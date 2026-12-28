"use client";

// The structural JSON diff of a change (V3, backend: app/services/json_diff.py):
// what changed in the data, by path. Paths and values come from the website:
// shown only as React text.

import { formatCount } from "@/lib/format";
import type { JsonChange, JsonDiff } from "@/types/api";

const LABELS: Record<JsonChange["op"], string> = {
  changed: "Changed",
  added: "Added",
  removed: "Removed",
};

export function JsonDiffView({
  diff,
  total,
  selected,
}: {
  diff: JsonDiff;
  /** All changes, also those not listed. */
  total: number;
  /** A JSONPath monitor: paths are positions in the list of selected values. */
  selected: boolean;
}) {
  const more = total - diff.changes.length;
  return (
    <div className="stack">
      <p className="muted small">
        A structural comparison of keys and values, not of what they mean.{" "}
        {selected ? "The selected values are compared as a list: $[0] is the first one. " : ""}
        In arrays, removed items are numbered as in the previous version, added and changed ones as
        in the current version.
      </p>
      {diff.approximate && (
        <p className="muted small">
          An array was too large to match item by item, so its changed part is shown as removed and
          added as a whole.
        </p>
      )}
      {diff.changes.length === 0 ? (
        <p className="muted">No changes in the data itself (only in its text form).</p>
      ) : (
        <ul className="json-changes" aria-label="Changed values">
          {diff.changes.map((change, index) => (
            <li key={index} className={`json-change json-${change.op}`}>
              <span className="json-op">{LABELS[change.op]}</span>{" "}
              <code className="break">{change.path}</code>
              {change.op === "changed" && (
                <div className="json-values">
                  <code className="break json-old">{change.old}</code>
                  <span aria-hidden="true"> → </span>
                  <span className="sr-only">{" became "}</span>
                  <code className="break json-new">{change.new}</code>
                </div>
              )}
              {change.op === "added" && (
                <div className="json-values">
                  <code className="break json-new">{change.new}</code>
                </div>
              )}
              {change.op === "removed" && (
                <div className="json-values">
                  <span className="muted">was </span>
                  <code className="break json-old">{change.old}</code>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
      {more > 0 && (
        <p className="muted small">
          … and {formatCount(more)} more change{more === 1 ? "" : "s"}, not listed (the counts above
          include them). The line-by-line diff and both versions below are complete.
        </p>
      )}
    </div>
  );
}
