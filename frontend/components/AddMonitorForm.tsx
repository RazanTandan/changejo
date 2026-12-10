"use client";

// Add-monitor flow: URL -> Preview -> name + interval -> Save.
// Nothing is saved until the user presses Save.

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import { IntervalSelect } from "@/components/IntervalSelect";
import { Notice, TextBlock } from "@/components/ui";
import { ApiError, apiPost, errorMessage } from "@/lib/api";
import { formatCount } from "@/lib/format";
import { useApi } from "@/lib/useApi";
import type { Monitor, PreviewResponse, PublicConfig } from "@/types/api";

/** Fields whose save errors are shown next to their own input. */
const FORM_FIELDS = ["name", "check_interval_seconds"];

type PreviewState =
  | { kind: "idle" }
  | { kind: "loading" }
  | { kind: "ok"; url: string; result: PreviewResponse }
  // ``saveable``: the website failed, not the URL itself; saving is still allowed.
  | { kind: "error"; url: string; message: string; saveable: boolean };

const DEFAULT_INTERVAL = 3600;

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
  const [preview, setPreview] = useState<PreviewState>({ kind: "idle" });
  const [name, setName] = useState("");
  const [interval, setIntervalSeconds] = useState<number>();
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<ApiError | string>();

  const min = config.data?.min_check_interval_seconds ?? 300;
  const max = config.data?.max_check_interval_seconds ?? 604_800;
  const chosenInterval = interval ?? Math.min(Math.max(DEFAULT_INTERVAL, min), max);
  const trimmedUrl = url.trim();
  const previewMatchesUrl = preview.kind !== "idle" && preview.kind !== "loading";
  const previewIsCurrent = previewMatchesUrl && preview.url === trimmedUrl;
  const canSave =
    previewIsCurrent && (preview.kind === "ok" || (preview.kind === "error" && preview.saveable));

  async function runPreview(event: FormEvent) {
    event.preventDefault();
    if (!trimmedUrl) return;
    setPreview({ kind: "loading" });
    setSaveError(undefined);
    try {
      const result = await apiPost<PreviewResponse>("/monitors/preview", { url: trimmedUrl });
      setPreview({ kind: "ok", url: trimmedUrl, result });
      if (!name.trim()) setName(suggestedName(result));
    } catch (error) {
      const saveable = error instanceof ApiError && error.status === 502;
      setPreview({ kind: "error", url: trimmedUrl, message: errorMessage(error), saveable });
    }
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    setSaving(true);
    setSaveError(undefined);
    try {
      const monitor = await apiPost<Monitor>("/monitors", {
        name: name.trim(),
        url: trimmedUrl,
        check_interval_seconds: chosenInterval,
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
        <h2 id="step-url">1. Page address</h2>
        <label htmlFor="url">URL</label>
        <div className="inline-field">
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
          <button type="submit" disabled={!trimmedUrl || preview.kind === "loading"}>
            {preview.kind === "loading" ? "Fetching…" : "Preview"}
          </button>
        </div>
        <p id="url-help" className="muted small">
          Public http(s) pages only. Pages are read as plain HTML; content that needs JavaScript or
          a login cannot be monitored.
        </p>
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

      {previewMatchesUrl && !previewIsCurrent && (
        <Notice tone="warning">The URL changed since the preview. Preview it again.</Notice>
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

function PreviewResult({ result }: { result: PreviewResponse }) {
  return (
    <div className="card stack">
      <h2>Preview</h2>
      <dl className="facts">
        <dt>Page title</dt>
        <dd>{result.title ?? <span className="muted">(none)</span>}</dd>
        <dt>Final URL</dt>
        <dd className="break">
          {result.final_url}
          {result.redirect_count > 0 && (
            <span className="muted">
              {" "}
              (after {result.redirect_count} redirect{result.redirect_count === 1 ? "" : "s"})
            </span>
          )}
        </dd>
        <dt>Response</dt>
        <dd>
          HTTP {result.status_code}, {result.content_type ?? "unknown type"}
        </dd>
        <dt>Text</dt>
        <dd>{formatCount(result.text_length)} characters</dd>
      </dl>
      {result.warnings.map((warning) => (
        <Notice key={warning} tone="warning">
          {warning}
        </Notice>
      ))}
      <h3>Text that will be monitored</h3>
      <TextBlock text={result.text} label="Extracted page text" />
      {result.text_preview_truncated && (
        <p className="muted small">
          Showing the first {formatCount(result.text.length)} of {formatCount(result.text_length)}{" "}
          characters.
        </p>
      )}
    </div>
  );
}
