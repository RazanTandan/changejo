"use client";

// "What to watch": extraction mode, plus the expression for modes that need one.
// Used when adding a monitor and when changing what an existing one watches.

import { EXAMPLES, MODE_LABELS, expressionName, needsExpression } from "@/lib/extraction";
import type { ExtractionMode } from "@/types/api";

export const EXPRESSION_MAX_LENGTH = 1000;

export function WatchFields({
  idPrefix,
  modes,
  mode,
  expression,
  onModeChange,
  onExpressionChange,
}: {
  idPrefix: string;
  /** Modes this backend supports, from /config. */
  modes: ExtractionMode[];
  mode: ExtractionMode;
  expression: string;
  onModeChange: (mode: ExtractionMode) => void;
  onExpressionChange: (expression: string) => void;
}) {
  const choices = modes.includes(mode) ? modes : [...modes, mode];
  const examples = EXAMPLES[mode] ?? [];
  return (
    <>
      <label htmlFor={`${idPrefix}-mode`}>What to watch</label>
      <select
        id={`${idPrefix}-mode`}
        value={mode}
        onChange={(event) => onModeChange(event.target.value as ExtractionMode)}
      >
        {choices.map((choice) => (
          <option key={choice} value={choice}>
            {MODE_LABELS[choice]}
          </option>
        ))}
      </select>
      {needsExpression(mode) && (
        <>
          <label htmlFor={`${idPrefix}-expression`}>{expressionName(mode)}</label>
          <input
            id={`${idPrefix}-expression`}
            className="mono"
            required
            spellCheck={false}
            autoComplete="off"
            maxLength={EXPRESSION_MAX_LENGTH}
            value={expression}
            onChange={(event) => onExpressionChange(event.target.value)}
            aria-describedby={`${idPrefix}-expression-help`}
          />
          <div id={`${idPrefix}-expression-help`} className="muted small stack-tight">
            <p>
              Only the matching parts are compared, so changes elsewhere on the page are ignored.
              {mode === "html_xpath" && " XPath 1.0, standard functions only."} The page is read as
              the HTML the server sends (the browser’s “View page source”), not as it looks after
              JavaScript has run, which is what the browser’s inspector shows.
            </p>
            {examples.length > 0 && (
              <ul className="examples">
                {examples.map((example) => (
                  <li key={example.expression}>
                    <code>{example.expression}</code> {example.meaning}
                  </li>
                ))}
              </ul>
            )}
          </div>
        </>
      )}
    </>
  );
}
