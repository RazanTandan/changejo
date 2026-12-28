"use client";

// What is compared (V3): the ignore rules (parts of what a monitor watches that
// are left out of the comparison, such as a timestamp or a visitor counter)
// and the comparison options ("ignore letter case", web pages only). They are
// edited together here, previewed against the live page, and saved after a
// confirmation (a change starts a new baseline).
// Backend rules: app/services/ignore_rules.py, app/services/comparison.py.

import { useState } from "react";

import { ConfirmDialog } from "@/components/ConfirmDialog";
import { PreviewResult } from "@/components/PreviewResult";
import { Notice } from "@/components/ui";
import { EXPRESSION_MAX_LENGTH } from "@/components/WatchFields";
import { apiPost, errorMessage } from "@/lib/api";
import {
  MAX_IGNORE_RULES,
  RULE_EXAMPLES,
  RULE_KIND_LABELS,
  describeRule,
  isJson,
  ruleKinds,
  sameRules,
  watchSettings,
} from "@/lib/extraction";
import type { IgnoreRule, IgnoreRuleKind, Monitor, PreviewResponse } from "@/types/api";

/** What the form saves (one PATCH). */
export interface ComparisonSettings {
  ignore_rules: IgnoreRule[];
  ignore_case: boolean;
}

type Preview =
  | { kind: "idle" }
  | { kind: "loading" }
  | { kind: "ok"; result: PreviewResponse }
  | { kind: "error"; message: string };

export function ComparisonForm({
  monitor,
  busy,
  onSave,
}: {
  monitor: Monitor;
  busy: boolean;
  /** Saves the new settings (PATCH); resolves when done, whatever the outcome. */
  onSave: (settings: ComparisonSettings) => Promise<void>;
}) {
  const kinds = ruleKinds(monitor.extraction_mode);
  const json = isJson(monitor.extraction_mode);
  const [rules, setRules] = useState<IgnoreRule[]>(monitor.ignore_rules);
  const [ignoreCase, setIgnoreCase] = useState(monitor.ignore_case);
  const [kind, setKind] = useState<IgnoreRuleKind>(kinds[0]);
  const [expression, setExpression] = useState("");
  const [preview, setPreview] = useState<Preview>({ kind: "idle" });
  const [confirming, setConfirming] = useState(false);

  const draft = expression.trim();
  const duplicate = rules.some((rule) => rule.kind === kind && rule.expression === draft);
  const full = rules.length >= MAX_IGNORE_RULES;
  const unchanged = sameRules(rules, monitor.ignore_rules) && ignoreCase === monitor.ignore_case;
  const examples = RULE_EXAMPLES[kind];
  const what = json ? "values" : "elements";

  function update(next: IgnoreRule[]) {
    setRules(next);
    setPreview({ kind: "idle" });
  }

  function undo() {
    update(monitor.ignore_rules);
    setIgnoreCase(monitor.ignore_case);
  }

  function add() {
    if (!draft || duplicate || full) return;
    update([...rules, { kind, expression: draft }]);
    setExpression("");
  }

  async function runPreview() {
    setPreview({ kind: "loading" });
    try {
      const result = await apiPost<PreviewResponse>("/monitors/preview", {
        url: monitor.url,
        ...watchSettings(monitor.extraction_mode, monitor.extraction_expression ?? ""),
        ignore_rules: rules,
        ignore_case: ignoreCase,
      });
      setPreview({ kind: "ok", result });
    } catch (error) {
      setPreview({ kind: "error", message: errorMessage(error) });
    }
  }

  return (
    <form
      className="stack url-change"
      aria-label="Ignore rules and normalization"
      onSubmit={(event) => {
        event.preventDefault();
        if (!unchanged) setConfirming(true);
      }}
    >
      <h3>Ignore rules</h3>
      <p className="muted small">
        Leave out details that change all the time, such as a timestamp, a visitor counter or an ad.
        Rules only remove {what} <em>inside</em> what is watched, and every check shows how many
        each rule removed. A broad rule can hide real changes: preview before saving. Changing the
        rules or the letter case option starts a <strong>new baseline</strong>.
      </p>

      {rules.length > 0 ? (
        <ol className="rule-list" aria-label="Ignore rules">
          {rules.map((rule, index) => (
            <li key={`${rule.kind}:${rule.expression}`}>
              <span className="mono break">{describeRule(rule)}</span>
              <button
                type="button"
                className="button-small"
                onClick={() => update(rules.filter((_, i) => i !== index))}
                aria-label={`Remove ignore rule ${index + 1}: ${describeRule(rule)}`}
              >
                Remove
              </button>
            </li>
          ))}
        </ol>
      ) : (
        <p className="muted">No ignore rules: everything watched is compared.</p>
      )}

      <label htmlFor="rule-expression">Add a rule</label>
      <div className="rule-add">
        {kinds.length > 1 && (
          <select
            aria-label="Kind of rule"
            value={kind}
            onChange={(event) => setKind(event.target.value as IgnoreRuleKind)}
          >
            {kinds.map((choice) => (
              <option key={choice} value={choice}>
                {RULE_KIND_LABELS[choice]}
              </option>
            ))}
          </select>
        )}
        <input
          id="rule-expression"
          className="mono"
          spellCheck={false}
          autoComplete="off"
          maxLength={EXPRESSION_MAX_LENGTH}
          placeholder={examples[0].expression}
          value={expression}
          onChange={(event) => setExpression(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter") {
              event.preventDefault(); // Enter adds the rule; it never saves
              add();
            }
          }}
          aria-describedby="rule-help"
        />
        <button type="button" onClick={add} disabled={!draft || duplicate || full}>
          Add
        </button>
      </div>
      <div id="rule-help" className="muted small stack-tight">
        {duplicate && <p>This rule is already in the list.</p>}
        {full && <p>A monitor can have at most {MAX_IGNORE_RULES} ignore rules.</p>}
        <p>
          {RULE_KIND_LABELS[kind]}
          {kind === "xpath" ? " (XPath 1.0, must select elements)" : ""}, for example:
        </p>
        <ul className="examples">
          {examples.map((example) => (
            <li key={example.expression}>
              <code>{example.expression}</code> {example.meaning}
            </li>
          ))}
        </ul>
      </div>

      <h3>Normalization</h3>
      <details className="explain">
        <summary>The standard clean-up (always on)</summary>
        {json ? (
          <p className="muted small">
            JSON is compared as <strong>canonical JSON</strong>: keys sorted, the same indentation,
            arrays kept in their order. Key order and spacing never count as a change; every value
            and its type still do (1, “1” and 1.0 differ).
          </p>
        ) : (
          <>
            <p className="muted small">
              Before comparing, the text is cleaned of formatting noise only. Words, numbers, dates,
              prices, punctuation, URLs and line order are never changed.
            </p>
            <ol className="muted small">
              <li>Line endings are made the same.</li>
              <li>Invisible characters (zero-width spaces, soft hyphens, …) are removed.</li>
              <li>Special spaces (non-breaking, thin, …) and tabs become normal spaces.</li>
              <li>Accented letters written in two ways become the same (Unicode NFC).</li>
              <li>Runs of spaces become one space, and lines are trimmed.</li>
              <li>At most one blank line in a row.</li>
            </ol>
          </>
        )}
      </details>
      <h4>Letter case</h4>
      {json ? (
        <p className="muted small">
          JSON values are data: they are always compared exactly, letter case included.
        </p>
      ) : (
        <>
          <label className="checkbox">
            <input
              type="checkbox"
              checked={ignoreCase}
              onChange={(event) => {
                setIgnoreCase(event.target.checked);
                setPreview({ kind: "idle" });
              }}
              aria-describedby="case-help"
            />
            Ignore letter case
          </label>
          <p id="case-help" className="muted small">
            “Sold out” and “SOLD OUT” then count as the same, so a change of letter case alone is
            never reported. Numbers, dates, prices, punctuation and line order still count. The
            saved text keeps its letters as they were; the compared text and the diffs are shown in
            lower case. Off by default.
          </p>
        </>
      )}

      <div className="actions">
        <button type="button" onClick={runPreview} disabled={preview.kind === "loading"}>
          {preview.kind === "loading" ? "Fetching…" : "Preview with these settings"}
        </button>
        <button type="submit" disabled={busy || unchanged}>
          Save comparison settings…
        </button>
        {!unchanged && (
          <button type="button" onClick={undo} disabled={busy}>
            Undo changes
          </button>
        )}
      </div>
      <div aria-live="polite">
        {preview.kind === "error" && (
          <Notice tone="error">
            <strong>Preview failed:</strong> {preview.message}
          </Notice>
        )}
        {preview.kind === "ok" && <PreviewResult result={preview.result} />}
      </div>

      <ConfirmDialog
        open={confirming}
        title="Save the comparison settings and start a new baseline?"
        confirmLabel="Save comparison settings"
        busy={busy}
        onConfirm={() => {
          void onSave({ ignore_rules: rules, ignore_case: ignoreCase }).finally(() =>
            setConfirming(false),
          );
        }}
        onCancel={() => setConfirming(false)}
      >
        <p>
          {rules.length > 0
            ? `${rules.length} ignore rule${rules.length === 1 ? "" : "s"} will apply.`
            : monitor.ignore_rules.length > 0
              ? "All ignore rules will be removed: everything watched will be compared."
              : "No ignore rules: everything watched will be compared."}
          {!json && (ignoreCase ? " Letter case will be ignored." : " Letter case will count.")}
        </p>
        <p>
          The next successful check becomes the new baseline. It will not be compared with the text
          saved under the old settings, so no change is reported for it. Existing history is kept.
        </p>
      </ConfirmDialog>
    </form>
  );
}
