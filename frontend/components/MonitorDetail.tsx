"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { use, useState, type FormEvent } from "react";

import { ConfirmDialog } from "@/components/ConfirmDialog";
import { HistoryTabs } from "@/components/HistoryTabs";
import { ComparisonForm, type ComparisonSettings } from "@/components/ComparisonForm";
import { IntervalSelect } from "@/components/IntervalSelect";
import { PreviewResult } from "@/components/PreviewResult";
import {
  ActiveBadge,
  ErrorState,
  Loading,
  MonitorStatusBadge,
  Notice,
  StaleNotice,
} from "@/components/ui";
import { WatchFields } from "@/components/WatchFields";
import { apiDelete, apiPatch, apiPost, errorMessage } from "@/lib/api";
import {
  describeRule,
  describeWatch,
  isJson,
  needsExpression,
  rulesFit,
  watchSettings,
} from "@/lib/extraction";
import { formatDateTime, formatInterval, formatRelative } from "@/lib/format";
import { useApi, useNow } from "@/lib/useApi";
import type {
  CheckRun,
  ExtractionMode,
  Monitor,
  PreviewResponse,
  PublicConfig,
} from "@/types/api";

const REFRESH_MS = 10_000;

/** Only http(s) URLs become links (the backend allows nothing else, but be strict). */
export function safeHref(url: string): string | undefined {
  return /^https?:\/\//i.test(url) ? url : undefined;
}

export type IdParams = Promise<{ id: string }>;

/** Entry point for the page: unwraps the route's ``params`` promise. */
export function MonitorDetailPage({ params }: { params: IdParams }) {
  const { id } = use(params);
  return <MonitorDetail id={id} />;
}

export function MonitorDetail({ id }: { id: string }) {
  const valid = /^[1-9]\d{0,15}$/.test(id);
  const monitor = useApi<Monitor>(valid ? `/monitors/${id}` : null, { pollMs: REFRESH_MS });
  const [historyVersion, setHistoryVersion] = useState(0);

  if (!valid) return <NotFound />;
  if (monitor.loading) return <Loading label="Loading monitor…" />;
  if (monitor.notFound) return <NotFound />;
  if (!monitor.data) {
    return (
      <ErrorState
        message={`Could not load the monitor: ${monitor.error ?? "no data"}`}
        onRetry={monitor.reload}
      />
    );
  }

  const refresh = () => {
    monitor.reload();
    setHistoryVersion((v) => v + 1);
  };

  return (
    <div className="stack">
      {/* A failed background refresh keeps the page (and any open form) usable. */}
      {monitor.error && <StaleNotice error={monitor.error} />}
      <Overview monitor={monitor.data} onChanged={refresh} />
      <HistoryTabs monitor={monitor.data} version={historyVersion} />
    </div>
  );
}

function NotFound() {
  return (
    <div className="empty">
      <h1>Monitor not found</h1>
      <p className="muted">It may have been deleted.</p>
      <Link href="/">Back to monitors</Link>
    </div>
  );
}

type Dialog = "delete" | "url" | "watch" | null;

type WatchPreview =
  | { kind: "idle" }
  | { kind: "loading" }
  | { kind: "ok"; result: PreviewResponse }
  | { kind: "error"; message: string };

function Overview({ monitor, onChanged }: { monitor: Monitor; onChanged: () => void }) {
  const router = useRouter();
  const now = useNow();
  const config = useApi<PublicConfig>("/config");
  const [busy, setBusy] = useState<string | null>(null);
  const [message, setMessage] = useState<{ tone: "ok" | "error" | "info"; text: string }>();
  const [editing, setEditing] = useState(false);
  const [dialog, setDialog] = useState<Dialog>(null);
  const [name, setName] = useState(monitor.name);
  const [interval, setIntervalSeconds] = useState(monitor.check_interval_seconds);
  const [newUrl, setNewUrl] = useState(monitor.url);
  const [watchMode, setWatchMode] = useState<ExtractionMode>(monitor.extraction_mode);
  const [watchExpression, setWatchExpression] = useState(monitor.extraction_expression ?? "");
  const [watchPreview, setWatchPreview] = useState<WatchPreview>({ kind: "idle" });

  type Message = { tone: "ok" | "error" | "info"; text: string };
  async function act(label: string, action: () => Promise<string | Message | void>) {
    setBusy(label);
    setMessage(undefined);
    try {
      const result = await action();
      if (typeof result === "string") setMessage({ tone: "ok", text: result });
      else if (result) setMessage(result);
      onChanged();
    } catch (error) {
      setMessage({ tone: "error", text: errorMessage(error) });
    } finally {
      setBusy(null);
    }
  }

  const checkNow = () =>
    act("check", async () => {
      const run = await apiPost<CheckRun>(`/monitors/${monitor.id}/check`);
      return { tone: run.status === "failed" ? "error" : "ok", text: describeRun(run) };
    });

  const togglePause = () =>
    act("pause", async () => {
      await apiPost(`/monitors/${monitor.id}/${monitor.is_active ? "pause" : "resume"}`);
      return monitor.is_active ? "Paused. No checks will run." : "Resumed. Checking now.";
    });

  function startEditing() {
    setName(monitor.name);
    setIntervalSeconds(monitor.check_interval_seconds);
    setNewUrl(monitor.url);
    setWatchMode(monitor.extraction_mode);
    setWatchExpression(monitor.extraction_expression ?? "");
    setWatchPreview({ kind: "idle" });
    setEditing(true);
    setMessage(undefined);
  }

  function saveSettings(event: FormEvent) {
    event.preventDefault();
    const body: Record<string, unknown> = {};
    if (name.trim() !== monitor.name) body.name = name.trim();
    if (interval !== monitor.check_interval_seconds) body.check_interval_seconds = interval;
    if (Object.keys(body).length === 0) {
      setEditing(false);
      return;
    }
    void act("save", async () => {
      await apiPatch(`/monitors/${monitor.id}`, body);
      setEditing(false);
      return "Settings saved.";
    });
  }

  function changeUrl() {
    void act("url", async () => {
      await apiPatch(`/monitors/${monitor.id}`, { url: newUrl.trim() });
      setDialog(null);
      setEditing(false);
      return "URL changed. A new baseline will be taken at the next check.";
    }).finally(() => setDialog(null));
  }

  // What the new settings would be sent as (no expression for modes without one).
  const watchBody = watchSettings(watchMode, watchExpression);
  const watchUnchanged =
    watchMode === monitor.extraction_mode &&
    (!needsExpression(watchMode) || watchExpression.trim() === monitor.extraction_expression);
  const watchIncomplete = needsExpression(watchMode) && !watchExpression.trim();

  function changeWatchSettings(mode: ExtractionMode) {
    setWatchMode(mode);
    setWatchPreview({ kind: "idle" });
  }

  async function previewWatch() {
    setWatchPreview({ kind: "loading" });
    try {
      const result = await apiPost<PreviewResponse>("/monitors/preview", {
        url: monitor.url,
        ...watchBody,
        // The current ignore rules and options apply to the new selection too
        // (if they suit it).
        ...(rulesFit(watchMode, monitor.ignore_rules)
          ? { ignore_rules: monitor.ignore_rules }
          : {}),
        ...(monitor.ignore_case && !isJson(watchMode) ? { ignore_case: true } : {}),
      });
      setWatchPreview({ kind: "ok", result });
    } catch (error) {
      setWatchPreview({ kind: "error", message: errorMessage(error) });
    }
  }

  function changeWatch() {
    void act("watch", async () => {
      await apiPatch(`/monitors/${monitor.id}`, watchBody);
      setDialog(null);
      setEditing(false);
      return "Now watching the new selection. A new baseline will be taken at the next check.";
    }).finally(() => setDialog(null));
  }

  function saveComparison(settings: ComparisonSettings): Promise<void> {
    return act("compared", async () => {
      await apiPatch(`/monitors/${monitor.id}`, settings);
      setEditing(false);
      return "Comparison settings saved. A new baseline will be taken at the next check.";
    });
  }

  async function remove() {
    setBusy("delete");
    try {
      await apiDelete(`/monitors/${monitor.id}`);
      router.push("/");
    } catch (error) {
      setDialog(null);
      setBusy(null);
      setMessage({ tone: "error", text: errorMessage(error) });
    }
  }

  const href = safeHref(monitor.url);
  const min = config.data?.min_check_interval_seconds ?? 300;
  const max = config.data?.max_check_interval_seconds ?? 604_800;
  const urlUnchanged = newUrl.trim() === monitor.url || !newUrl.trim();
  const modes = config.data?.extraction_modes ?? [monitor.extraction_mode];

  return (
    <section className="stack" aria-labelledby="monitor-title">
      <div className="title-row">
        <h1 id="monitor-title">{monitor.name}</h1>
        <span className="badges">
          <MonitorStatusBadge monitor={monitor} />
          <ActiveBadge active={monitor.is_active} />
        </span>
      </div>
      <p className="break">
        {href ? (
          <a href={href} target="_blank" rel="noopener noreferrer">
            {monitor.url}
          </a>
        ) : (
          monitor.url
        )}
      </p>

      <LatestResult monitor={monitor} />

      <dl className="facts card">
        <dt>Last attempt</dt>
        <dd>
          {formatDateTime(monitor.last_attempt_at)}
          {monitor.last_attempt_at && (
            <span className="muted"> ({formatRelative(monitor.last_attempt_at, now)})</span>
          )}
        </dd>
        <dt>Last success</dt>
        <dd>{monitor.last_success_at ? formatDateTime(monitor.last_success_at) : "Never"}</dd>
        <dt>{monitor.is_active && monitor.retry_attempt > 0 ? "Next retry" : "Next check"}</dt>
        <dd>
          {monitor.is_active ? (
            <>
              {formatDateTime(monitor.next_check_at)}
              <span className="muted"> ({formatRelative(monitor.next_check_at, now)})</span>
              {monitor.retry_attempt > 0 && (
                <span className="muted">
                  {" "}
                  · retry {monitor.retry_attempt}
                  {config.data ? ` of ${config.data.max_retries}` : ""} after a temporary failure
                </span>
              )}
            </>
          ) : (
            "Paused"
          )}
        </dd>
        <dt>Watching</dt>
        <dd className="break">
          {describeWatch(monitor.extraction_mode, monitor.extraction_expression)}
        </dd>
        {monitor.ignore_rules.length > 0 && (
          <>
            <dt>Ignoring</dt>
            <dd>
              <ul className="plain-list">
                {monitor.ignore_rules.map((rule) => (
                  <li key={`${rule.kind}:${rule.expression}`} className="break">
                    {describeRule(rule)}
                  </li>
                ))}
              </ul>
            </dd>
          </>
        )}
        {monitor.ignore_case && (
          <>
            <dt>Letter case</dt>
            <dd>ignored (“Sold out” = “SOLD OUT”)</dd>
          </>
        )}
        <dt>Check every</dt>
        <dd>{formatInterval(monitor.check_interval_seconds)}</dd>
        <dt>Created</dt>
        <dd>{formatDateTime(monitor.created_at)}</dd>
      </dl>

      <div className="actions" role="group" aria-label="Monitor actions">
        <button
          type="button"
          className="button-primary"
          onClick={checkNow}
          disabled={busy !== null || !monitor.is_active}
          title={monitor.is_active ? undefined : "Resume the monitor to check it"}
        >
          {busy === "check" ? "Checking…" : "Check now"}
        </button>
        <button type="button" onClick={togglePause} disabled={busy !== null}>
          {monitor.is_active ? "Pause" : "Resume"}
        </button>
        <button type="button" onClick={startEditing} disabled={busy !== null || editing}>
          Edit
        </button>
        <button
          type="button"
          className="button-danger"
          onClick={() => setDialog("delete")}
          disabled={busy !== null}
        >
          Delete
        </button>
      </div>
      <div aria-live="polite">{message && <Notice tone={message.tone}>{message.text}</Notice>}</div>

      {editing && (
        <div className="card stack">
          <form onSubmit={saveSettings} className="stack" aria-labelledby="edit-title">
            <h2 id="edit-title">Edit monitor</h2>
            <label htmlFor="edit-name">Name</label>
            <input
              id="edit-name"
              required
              maxLength={200}
              value={name}
              onChange={(event) => setName(event.target.value)}
            />
            <label htmlFor="edit-interval">Check every</label>
            <IntervalSelect
              id="edit-interval"
              min={min}
              max={max}
              value={interval}
              onChange={setIntervalSeconds}
            />
            <div className="actions">
              <button
                type="submit"
                className="button-primary"
                disabled={busy !== null || !name.trim()}
              >
                {busy === "save" ? "Saving…" : "Save"}
              </button>
              <button type="button" onClick={() => setEditing(false)} disabled={busy !== null}>
                Cancel
              </button>
            </div>
          </form>
          <form
            className="stack url-change"
            aria-labelledby="url-title"
            onSubmit={(event) => {
              event.preventDefault();
              if (!urlUnchanged) setDialog("url");
            }}
          >
            <h3 id="url-title">Change URL</h3>
            <p className="muted small">
              Changing the URL starts a <strong>new baseline</strong>: the new page is not compared
              with the old one. Existing history is kept.
            </p>
            <label htmlFor="edit-url">New URL</label>
            <input
              id="edit-url"
              type="url"
              required
              value={newUrl}
              onChange={(event) => setNewUrl(event.target.value)}
            />
            <div className="actions">
              <button type="submit" disabled={busy !== null || urlUnchanged}>
                Change URL…
              </button>
            </div>
          </form>
          {(modes.length > 1 || monitor.extraction_mode !== "html_full_page") && (
            <form
              className="stack url-change"
              aria-labelledby="watch-title"
              onSubmit={(event) => {
                event.preventDefault();
                if (!watchUnchanged && !watchIncomplete) setDialog("watch");
              }}
            >
              <h3 id="watch-title">Change what is watched</h3>
              <p className="muted small">
                Watching something else also starts a <strong>new baseline</strong>: the new text is
                not compared with the old one. Existing history is kept.
              </p>
              <WatchFields
                idPrefix="edit-watch"
                modes={modes}
                mode={watchMode}
                expression={watchExpression}
                onModeChange={changeWatchSettings}
                onExpressionChange={(value) => {
                  setWatchExpression(value);
                  setWatchPreview({ kind: "idle" });
                }}
              />
              <div className="actions">
                <button
                  type="button"
                  onClick={previewWatch}
                  disabled={watchIncomplete || watchPreview.kind === "loading"}
                >
                  {watchPreview.kind === "loading" ? "Fetching…" : "Preview"}
                </button>
                <button type="submit" disabled={busy !== null || watchUnchanged || watchIncomplete}>
                  Change what is watched…
                </button>
              </div>
              <div aria-live="polite">
                {watchPreview.kind === "error" && (
                  <Notice tone="error">
                    <strong>Preview failed:</strong> {watchPreview.message}
                  </Notice>
                )}
                {watchPreview.kind === "ok" && <PreviewResult result={watchPreview.result} />}
              </div>
              {!rulesFit(watchMode, monitor.ignore_rules) && (
                <p className="muted small">
                  The current ignore rules are for {isJson(watchMode) ? "HTML" : "JSON"}: remove
                  them under “What is compared” first, or this change is refused.
                </p>
              )}
              {monitor.ignore_case && isJson(watchMode) && (
                <p className="muted small">
                  “Ignore letter case” only works for web pages: turn it off under “What is
                  compared” first, or this change is refused.
                </p>
              )}
            </form>
          )}
          <ComparisonForm monitor={monitor} busy={busy !== null} onSave={saveComparison} />
        </div>
      )}

      <ConfirmDialog
        open={dialog === "delete"}
        title="Delete this monitor?"
        confirmLabel="Delete monitor"
        danger
        busy={busy === "delete"}
        onConfirm={remove}
        onCancel={() => setDialog(null)}
      >
        <p>
          “{monitor.name}” and <strong>all of its history</strong> (checks, saved versions, and
          changes) will be permanently deleted.
        </p>
      </ConfirmDialog>
      <ConfirmDialog
        open={dialog === "url"}
        title="Change the URL and start a new baseline?"
        confirmLabel="Change URL"
        busy={busy === "url"}
        onConfirm={changeUrl}
        onCancel={() => setDialog(null)}
      >
        <p className="break">
          New URL: <strong>{newUrl.trim()}</strong>
        </p>
        <p>
          The next successful check becomes the new baseline. It will not be compared with the old
          page, so no change is reported for it. Existing history is kept.
        </p>
      </ConfirmDialog>
      <ConfirmDialog
        open={dialog === "watch"}
        title="Watch something else and start a new baseline?"
        confirmLabel="Change what is watched"
        busy={busy === "watch"}
        onConfirm={changeWatch}
        onCancel={() => setDialog(null)}
      >
        <p className="break">
          Now:{" "}
          <strong>{describeWatch(monitor.extraction_mode, monitor.extraction_expression)}</strong>
          <br />
          New: <strong>{describeWatch(watchMode, watchExpression.trim() || null)}</strong>
        </p>
        <p>
          The next successful check becomes the new baseline. It will not be compared with what was
          watched before, so no change is reported for it. Existing history is kept.
        </p>
      </ConfirmDialog>
    </section>
  );
}

function LatestResult({ monitor }: { monitor: Monitor }) {
  if (monitor.last_status === "failed") {
    return (
      <Notice tone="error">
        <p>
          <strong>The last check failed:</strong> {monitor.last_error ?? "unknown error"}
        </p>
        <p>
          {monitor.last_success_at
            ? `The last successful version (${formatDateTime(monitor.last_success_at)}) is kept and is still used for comparison.`
            : "There has been no successful check yet, so there is no baseline."}
        </p>
        {monitor.is_active && monitor.retry_attempt > 0 && (
          <p>This looks temporary, so it is retried automatically (see Next retry below).</p>
        )}
      </Notice>
    );
  }
  if (monitor.last_status === "pending") {
    return (
      <Notice tone="info">
        Waiting for the first successful check. It will be saved as the baseline.
      </Notice>
    );
  }
  return null;
}

export function describeRun(run: CheckRun): string {
  switch (run.status) {
    case "baseline":
      return "Check finished: baseline saved.";
    case "unchanged":
      return run.not_modified
        ? "Check finished: no change (the website answered “not modified”)."
        : "Check finished: no change.";
    case "changed":
      return "Check finished: the page changed. See Changes below.";
    case "failed":
      return `Check failed: ${run.error_message ?? "unknown error"}${
        run.retry_at ? ` It will be retried at ${formatDateTime(run.retry_at)}.` : ""
      }`;
    default:
      return "Check started.";
  }
}
