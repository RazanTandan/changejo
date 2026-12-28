"use client";

// The monitor page's "Comparison settings" card (V3): what is watched, the
// ignore rules and the normalization, i.e. everything that decides which text
// is compared. Collapsed by default, so simple monitoring stays simple. Each
// saved change creates a new settings version and starts a new baseline.

import { useState } from "react";

import { ComparisonForm, type ComparisonSettings } from "@/components/ComparisonForm";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { PreviewResult } from "@/components/PreviewResult";
import { Notice } from "@/components/ui";
import { WatchFields } from "@/components/WatchFields";
import { apiPatch, apiPost, errorMessage } from "@/lib/api";
import { describeWatch, isJson, needsExpression, rulesFit, watchSettings } from "@/lib/extraction";
import { describeSettings } from "@/lib/settings";
import type { ExtractionMode, Monitor, PreviewResponse } from "@/types/api";

type WatchPreview =
  | { kind: "idle" }
  | { kind: "loading" }
  | { kind: "ok"; result: PreviewResponse }
  | { kind: "error"; message: string };

/** Runs an action, shows its result message and reloads the monitor. */
export type Act = (label: string, action: () => Promise<string | void>) => Promise<void>;

export function ComparisonSettingsCard({
  monitor,
  modes,
  busy,
  act,
}: {
  monitor: Monitor;
  modes: ExtractionMode[];
  busy: boolean;
  act: Act;
}) {
  const [open, setOpen] = useState(false);
  return (
    <details
      className="card comparison-settings"
      open={open}
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary>
        <span className="summary-title">Comparison settings</span>
        <span className="muted small summary-detail">
          {monitor.settings_version !== null && `version ${monitor.settings_version} · `}
          {describeSettings(monitor)}
        </span>
      </summary>
      {open && (
        // Remounted for each new settings version: the forms start from it.
        <Sections
          key={`${monitor.settings_version}:${monitor.url_revision}`}
          monitor={monitor}
          modes={modes}
          busy={busy}
          act={act}
        />
      )}
    </details>
  );
}

function Sections({
  monitor,
  modes,
  busy,
  act,
}: {
  monitor: Monitor;
  modes: ExtractionMode[];
  busy: boolean;
  act: Act;
}) {
  const [mode, setMode] = useState<ExtractionMode>(monitor.extraction_mode);
  const [expression, setExpression] = useState(monitor.extraction_expression ?? "");
  const [preview, setPreview] = useState<WatchPreview>({ kind: "idle" });
  const [confirming, setConfirming] = useState(false);

  // What the new settings would be sent as (no expression for modes without one).
  const body = watchSettings(mode, expression);
  const unchanged =
    mode === monitor.extraction_mode &&
    (!needsExpression(mode) || expression.trim() === monitor.extraction_expression);
  const incomplete = needsExpression(mode) && !expression.trim();
  const canChooseWatch = modes.length > 1 || monitor.extraction_mode !== "html_full_page";

  async function runPreview() {
    setPreview({ kind: "loading" });
    try {
      const result = await apiPost<PreviewResponse>("/monitors/preview", {
        url: monitor.url,
        ...body,
        // The current ignore rules and options apply to the new selection too
        // (if they suit it).
        ...(rulesFit(mode, monitor.ignore_rules) ? { ignore_rules: monitor.ignore_rules } : {}),
        ...(monitor.ignore_case && !isJson(mode) ? { ignore_case: true } : {}),
      });
      setPreview({ kind: "ok", result });
    } catch (error) {
      setPreview({ kind: "error", message: errorMessage(error) });
    }
  }

  function changeWatch() {
    void act("watch", async () => {
      await apiPatch(`/monitors/${monitor.id}`, body);
      return "Now watching the new selection. A new baseline will be taken at the next check.";
    }).finally(() => setConfirming(false));
  }

  function saveComparison(settings: ComparisonSettings): Promise<void> {
    return act("compared", async () => {
      await apiPatch(`/monitors/${monitor.id}`, settings);
      return "Comparison settings saved. A new baseline will be taken at the next check.";
    });
  }

  return (
    <div className="stack">
      <p className="muted small">
        These settings decide which text is compared. Saving a change creates a new{" "}
        <strong>settings version</strong> and starts a <strong>new baseline</strong>: the next text
        is not compared with text saved under other settings, so no change is reported for it. Old
        versions and their history are kept (see the Settings tab under History).
      </p>

      <form
        className="stack url-change"
        aria-labelledby="watch-title"
        onSubmit={(event) => {
          event.preventDefault();
          if (!unchanged && !incomplete) setConfirming(true);
        }}
      >
        <h3 id="watch-title">What is watched</h3>
        {canChooseWatch ? (
          <>
            <WatchFields
              idPrefix="edit-watch"
              modes={modes}
              mode={mode}
              expression={expression}
              onModeChange={(value) => {
                setMode(value);
                setPreview({ kind: "idle" });
              }}
              onExpressionChange={(value) => {
                setExpression(value);
                setPreview({ kind: "idle" });
              }}
            />
            <div className="actions">
              <button
                type="button"
                onClick={runPreview}
                disabled={incomplete || preview.kind === "loading"}
              >
                {preview.kind === "loading" ? "Fetching…" : "Preview"}
              </button>
              <button type="submit" disabled={busy || unchanged || incomplete}>
                Change what is watched…
              </button>
            </div>
            <div aria-live="polite">
              {preview.kind === "error" && (
                <Notice tone="error">
                  <strong>Preview failed:</strong> {preview.message}
                </Notice>
              )}
              {preview.kind === "ok" && <PreviewResult result={preview.result} />}
            </div>
            {!rulesFit(mode, monitor.ignore_rules) && (
              <p className="muted small">
                The current ignore rules are for {isJson(mode) ? "HTML" : "JSON"}: remove them under
                “Ignore rules” below first, or this change is refused.
              </p>
            )}
            {monitor.ignore_case && isJson(mode) && (
              <p className="muted small">
                “Ignore letter case” only works for web pages: turn it off under “Normalization”
                below first, or this change is refused.
              </p>
            )}
          </>
        ) : (
          <p className="muted small">The whole page (the only option this server allows).</p>
        )}
      </form>

      <ComparisonForm monitor={monitor} busy={busy} onSave={saveComparison} />

      <ConfirmDialog
        open={confirming}
        title="Watch something else and start a new baseline?"
        confirmLabel="Change what is watched"
        busy={busy}
        onConfirm={changeWatch}
        onCancel={() => setConfirming(false)}
      >
        <p className="break">
          Now:{" "}
          <strong>{describeWatch(monitor.extraction_mode, monitor.extraction_expression)}</strong>
          <br />
          New: <strong>{describeWatch(mode, expression.trim() || null)}</strong>
        </p>
        <p>
          The next successful check becomes the new baseline. It will not be compared with what was
          watched before, so no change is reported for it. Existing history is kept.
        </p>
      </ConfirmDialog>
    </div>
  );
}
