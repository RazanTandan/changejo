"use client";

// Ignore rules (V3): parts of what a monitor watches that are left out of the
// comparison, such as a timestamp or a visitor counter. Rules are listed,
// added and removed here, previewed against the live page, and saved after a
// confirmation (a change of rules starts a new baseline).
// Backend rules: app/services/ignore_rules.py.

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

type Preview =
  | { kind: "idle" }
  | { kind: "loading" }
  | { kind: "ok"; result: PreviewResponse }
  | { kind: "error"; message: string };

export function IgnoreRulesForm({
  monitor,
  busy,
  onSave,
}: {
  monitor: Monitor;
  busy: boolean;
  /** Saves the new list (PATCH); resolves when done, whatever the outcome. */
  onSave: (rules: IgnoreRule[]) => Promise<void>;
}) {
  const kinds = ruleKinds(monitor.extraction_mode);
  const [rules, setRules] = useState<IgnoreRule[]>(monitor.ignore_rules);
  const [kind, setKind] = useState<IgnoreRuleKind>(kinds[0]);
  const [expression, setExpression] = useState("");
  const [preview, setPreview] = useState<Preview>({ kind: "idle" });
  const [confirming, setConfirming] = useState(false);

  const draft = expression.trim();
  const duplicate = rules.some((rule) => rule.kind === kind && rule.expression === draft);
  const full = rules.length >= MAX_IGNORE_RULES;
  const unchanged = sameRules(rules, monitor.ignore_rules);
  const examples = RULE_EXAMPLES[kind];
  const what = isJson(monitor.extraction_mode) ? "values" : "elements";

  function update(next: IgnoreRule[]) {
    setRules(next);
    setPreview({ kind: "idle" });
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
      });
      setPreview({ kind: "ok", result });
    } catch (error) {
      setPreview({ kind: "error", message: errorMessage(error) });
    }
  }

  return (
    <form
      className="stack url-change"
      aria-labelledby="rules-title"
      onSubmit={(event) => {
        event.preventDefault();
        if (!unchanged) setConfirming(true);
      }}
    >
      <h3 id="rules-title">Ignore parts of what is watched</h3>
      <p className="muted small">
        Leave out details that change all the time, such as a timestamp, a visitor counter or an ad.
        Rules only remove {what} <em>inside</em> what is watched, and every check shows how many
        each rule removed. A broad rule can hide real changes: preview before saving. Changing the
        rules starts a <strong>new baseline</strong>.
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

      <div className="actions">
        <button type="button" onClick={runPreview} disabled={preview.kind === "loading"}>
          {preview.kind === "loading" ? "Fetching…" : "Preview with these rules"}
        </button>
        <button type="submit" disabled={busy || unchanged}>
          Save ignore rules…
        </button>
        {!unchanged && (
          <button type="button" onClick={() => update(monitor.ignore_rules)} disabled={busy}>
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
        title="Save the ignore rules and start a new baseline?"
        confirmLabel="Save ignore rules"
        busy={busy}
        onConfirm={() => {
          void onSave(rules).finally(() => setConfirming(false));
        }}
        onCancel={() => setConfirming(false)}
      >
        <p>
          {rules.length === 0
            ? "All ignore rules will be removed: everything watched will be compared."
            : `${rules.length} ignore rule${rules.length === 1 ? "" : "s"} will apply.`}
        </p>
        <p>
          The next successful check becomes the new baseline. It will not be compared with the text
          saved under the old rules, so no change is reported for it. Existing history is kept.
        </p>
      </ConfirmDialog>
    </form>
  );
}
