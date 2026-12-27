"use client";

// Add-monitor flow: URL + what to watch -> Preview -> name + interval -> Save.
// Nothing is saved until the user presses Save.

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import { IntervalSelect } from "@/components/IntervalSelect";
import { PreviewResult } from "@/components/PreviewResult";
import { Notice } from "@/components/ui";
import { WatchFields } from "@/components/WatchFields";
import { ApiError, apiPost, errorMessage } from "@/lib/api";
import { needsExpression, watchSettings, type WatchSettings } from "@/lib/extraction";
import { useApi } from "@/lib/useApi";
import type { ExtractionMode, Monitor, PreviewResponse, PublicConfig } from "@/types/api";

/** Fields whose save errors are shown next to their own input. */
const FORM_FIELDS = ["name", "check_interval_seconds"];

/** What a preview was made for: saving needs a preview of exactly these settings. */
interface WatchRequest extends WatchSettings {
  url: string;
}

type PreviewState =
  | { kind: "idle" }
  | { kind: "loading" }
  | { kind: "ok"; request: WatchRequest; result: PreviewResponse }
  // ``saveable``: the website failed, not the URL or settings; saving is still allowed.
  | { kind: "error"; request: WatchRequest; message: string; saveable: boolean };

const DEFAULT_INTERVAL = 3600;
const FULL_PAGE_ONLY: ExtractionMode[] = ["html_full_page"];

function sameRequest(a: WatchRequest, b: WatchRequest): boolean {
  return (
    a.url === b.url &&
    a.extraction_mode === b.extraction_mode &&
    a.extraction_expression === b.extraction_expression
  );
}

function suggestedName(result: PreviewResponse): string {
  if (result.title) return result.title.slice(0, 200);
  try {
    return new URL(result.final_url).hostname;
  } catch {
    return "";
  }
}

export function AddMonitorForm() {
  const router = useRouter();
  const config = useApi<PublicConfig>("/config");
  const [url, setUrl] = useState("");
  const [mode, setMode] = useState<ExtractionMode>("html_full_page");
  const [expression, setExpression] = useState("");
  const [preview, setPreview] = useState<PreviewState>({ kind: "idle" });
  const [name, setName] = useState("");
  const [interval, setIntervalSeconds] = useState<number>();
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<ApiError | string>();

  const min = config.data?.min_check_interval_seconds ?? 300;
  const max = config.data?.max_check_interval_seconds ?? 604_800;
  const chosenInterval = interval ?? Math.min(Math.max(DEFAULT_INTERVAL, min), max);
  const modes = config.data?.extraction_modes ?? FULL_PAGE_ONLY;
  const trimmedUrl = url.trim();
  const request: WatchRequest = { url: trimmedUrl, ...watchSettings(mode, expression) };
  const missingExpression = needsExpression(mode) && !expression.trim();
  const previewDone = preview.kind === "ok" || preview.kind === "error";
  const previewIsCurrent = previewDone && sameRequest(preview.request, request);
  const canSave =
    previewIsCurrent && (preview.kind === "ok" || (preview.kind === "error" && preview.saveable));

  async function runPreview(event: FormEvent) {
    event.preventDefault();
    if (!trimmedUrl || missingExpression) return;
    setPreview({ kind: "loading" });
    setSaveError(undefined);
    try {
      const result = await apiPost<PreviewResponse>("/monitors/preview", request);
      setPreview({ kind: "ok", request, result });
      if (!name.trim()) setName(suggestedName(result));
    } catch (error) {
      const saveable = error instanceof ApiError && error.status === 502;
      setPreview({ kind: "error", request, message: errorMessage(error), saveable });
    }
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    setSaving(true);
    setSaveError(undefined);
    try {
      // The whole page is the default: the request stays as in V1 for it.
      const { url: monitorUrl, ...watch } = request;
      const monitor = await apiPost<Monitor>("/monitors", {
        name: name.trim(),
        url: monitorUrl,
        check_interval_seconds: chosenInterval,
        ...(watch.extraction_mode === "html_full_page" ? {} : watch),
      });
      router.push(`/monitors/${monitor.id}`);
    } catch (error) {
      setSaveError(error instanceof ApiError ? error : errorMessage(error));
      setSaving(false);
    }
  }

  const fieldError = (field: string) =>
    saveError instanceof ApiError ? saveError.fieldMessage(field) : undefined;
  // Errors for fields shown next to an input appear there; anything else appears here.
  const unplacedErrors =
    saveError instanceof ApiError
      ? saveError.fieldErrors.filter((e) => !FORM_FIELDS.includes(e.field))
      : [];
  const generalSaveError =
    saveError instanceof ApiError
      ? saveError.fieldErrors.length
        ? unplacedErrors.map((e) => e.message).join(" ") || undefined
        : saveError.message
      : saveError;

  return (
    <div className="stack">
      <form onSubmit={runPreview} className="card stack" aria-labelledby="step-url">
        <h2 id="step-url">1. What to monitor</h2>
        <label htmlFor="url">URL</label>
        <input
          id="url"
          type="url"
          inputMode="url"
          autoComplete="url"
          required
          placeholder="https://example.com/page"
          value={url}
          onChange={(event) => setUrl(event.target.value)}
          aria-describedby="url-help"
        />
        <p id="url-help" className="muted small">
          Public http(s) pages or JSON APIs only. Pages are read as plain HTML; content that needs
          JavaScript or a login cannot be monitored.
        </p>
        {modes.length > 1 && (
          <WatchFields
            idPrefix="watch"
            modes={modes}
            mode={mode}
            expression={expression}
            onModeChange={setMode}
            onExpressionChange={setExpression}
          />
        )}
        <div className="actions">
          <button
            type="submit"
            disabled={!trimmedUrl || missingExpression || preview.kind === "loading"}
          >
            {preview.kind === "loading" ? "Fetching…" : "Preview"}
          </button>
        </div>
      </form>

      <section aria-live="polite" aria-busy={preview.kind === "loading"}>
        {preview.kind === "error" && (
          <Notice tone="error">
            <p>
              <strong>Preview failed:</strong> {preview.message}
            </p>
            {preview.saveable && (
              <p>You can still save this monitor; it will keep trying at each scheduled check.</p>
            )}
          </Notice>
        )}
        {preview.kind === "ok" && <PreviewResult result={preview.result} />}
      </section>

      {previewDone && !previewIsCurrent && (
        <Notice tone="warning">
          {preview.request.url !== request.url ? "The URL" : "What to watch"} changed since the
          preview. Preview it again.
        </Notice>
      )}

      {canSave && (
        <form onSubmit={save} className="card stack" aria-labelledby="step-save" noValidate>
          <h2 id="step-save">2. Name and schedule</h2>
          <label htmlFor="name">Name</label>
          <input
            id="name"
            required
            maxLength={200}
            value={name}
            onChange={(event) => setName(event.target.value)}
            aria-invalid={fieldError("name") ? true : undefined}
            aria-describedby={fieldError("name") ? "name-error" : undefined}
          />
          {fieldError("name") && (
            <p id="name-error" className="field-error">
              {fieldError("name")}
            </p>
          )}
          <label htmlFor="interval">Check every</label>
          <IntervalSelect
            id="interval"
            min={min}
            max={max}
            value={chosenInterval}
            onChange={setIntervalSeconds}
          />
          {fieldError("check_interval_seconds") && (
            <p className="field-error">{fieldError("check_interval_seconds")}</p>
          )}
          <p className="muted small">
            The first successful check (right after saving) becomes the <strong>baseline</strong>:
            the version later checks are compared with. No change is reported for it.
          </p>
          {generalSaveError && <Notice tone="error">{generalSaveError}</Notice>}
          <div className="actions">
            <button type="submit" className="button-primary" disabled={saving || !name.trim()}>
              {saving ? "Saving…" : "Save monitor"}
            </button>
          </div>
        </form>
      )}
    </div>
  );
}
