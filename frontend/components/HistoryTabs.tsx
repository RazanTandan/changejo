"use client";

import Link from "next/link";
import { useEffect, useRef, useState, type KeyboardEvent } from "react";

import { ErrorState, Loading, Pagination, RunStatusBadge } from "@/components/ui";
import { summaryParts } from "@/lib/diff";
import { describeWatch } from "@/lib/extraction";
import { formatCount, formatDateTime } from "@/lib/format";
import { FAILURE_LABELS, retryLabel, retryOutcome } from "@/lib/reliability";
import { useApi } from "@/lib/useApi";
import type { ChangeSummary, CheckRun, Monitor, ObservationSummary, Page } from "@/types/api";

const PAGE_SIZE = 20;
const REFRESH_MS = 15_000;

const TABS = [
  { key: "changes", label: "Changes" },
  { key: "checks", label: "Check history" },
  { key: "versions", label: "Saved versions" },
] as const;
type TabKey = (typeof TABS)[number]["key"];

export function HistoryTabs({ monitor, version }: { monitor: Monitor; version: number }) {
  const [tab, setTab] = useState<TabKey>("changes");
  const tabRefs = useRef<Record<string, HTMLButtonElement | null>>({});

  // Arrow keys move between tabs (standard tablist keyboard behavior).
  function onKeyDown(event: KeyboardEvent) {
    const index = TABS.findIndex((t) => t.key === tab);
    let next = index;
    if (event.key === "ArrowRight") next = (index + 1) % TABS.length;
    else if (event.key === "ArrowLeft") next = (index - 1 + TABS.length) % TABS.length;
    else return;
    event.preventDefault();
    setTab(TABS[next].key);
    tabRefs.current[TABS[next].key]?.focus();
  }

  return (
    <section className="card" aria-label="History">
      <div role="tablist" aria-label="History" className="tabs" onKeyDown={onKeyDown}>
        {TABS.map((t) => (
          <button
            key={t.key}
            ref={(element) => {
              tabRefs.current[t.key] = element;
            }}
            type="button"
            role="tab"
            id={`tab-${t.key}`}
            aria-selected={tab === t.key}
            aria-controls={`panel-${t.key}`}
            tabIndex={tab === t.key ? 0 : -1}
            onClick={() => setTab(t.key)}
          >
            {t.label}
          </button>
        ))}
      </div>
      <div role="tabpanel" id={`panel-${tab}`} aria-labelledby={`tab-${tab}`}>
        {tab === "changes" && <ChangesList monitorId={monitor.id} version={version} />}
        {tab === "checks" && <ChecksList monitorId={monitor.id} version={version} />}
        {tab === "versions" && <VersionsList monitor={monitor} version={version} />}
      </div>
    </section>
  );
}

/** Loads one page of a monitor's history; reloads when ``version`` changes. */
function useHistory<T>(path: string, version: number) {
  const [offset, setOffset] = useState(0);
  const result = useApi<Page<T>>(`${path}?limit=${PAGE_SIZE}&offset=${offset}`, {
    pollMs: REFRESH_MS,
  });
  const { reload } = result;
  const first = useRef(true);
  useEffect(() => {
    if (first.current) {
      first.current = false;
      return;
    }
    reload();
  }, [version, reload]);
  return { ...result, offset, setOffset };
}

function ChangesList({ monitorId, version }: { monitorId: number; version: number }) {
  const history = useHistory<ChangeSummary>(`/monitors/${monitorId}/changes`, version);
  if (history.loading) return <Loading />;
  if (history.error || !history.data)
    return <ErrorState message={history.error ?? "No data"} onRetry={history.reload} />;
  if (history.data.total === 0)
    return (
      <p className="muted">
        No changes detected yet. When the page text changes, each change appears here with a
        readable diff.
      </p>
    );
  return (
    <>
      <ul className="history-list">
        {history.data.items.map((change) => (
          <li key={change.id}>
            <Link href={`/changes/${change.id}`}>{formatDateTime(change.created_at)}</Link>
            <span className="diff-counts">
              <span className="count-added">+{formatCount(change.added_lines)}</span>{" "}
              <span className="count-removed">−{formatCount(change.removed_lines)}</span>
              <span className="sr-only">
                {" "}
                ({change.added_lines} lines added, {change.removed_lines} removed)
              </span>
              {change.diff_format === "json-1" && change.paths_changed !== null && (
                <span className="muted small"> · {summaryParts(change)[1]}</span>
              )}
            </span>
          </li>
        ))}
      </ul>
      <Pagination {...history.data} onChange={history.setOffset} />
    </>
  );
}

function ChecksList({ monitorId, version }: { monitorId: number; version: number }) {
  const history = useHistory<CheckRun>(`/monitors/${monitorId}/checks`, version);
  if (history.loading) return <Loading />;
  if (history.error || !history.data)
    return <ErrorState message={history.error ?? "No data"} onRetry={history.reload} />;
  if (history.data.total === 0) return <p className="muted">No checks have run yet.</p>;
  return (
    <>
      <div className="table-wrap">
        <table className="history-table">
          <caption className="sr-only">Check history</caption>
          <thead>
            <tr>
              <th scope="col">Started</th>
              <th scope="col">Result</th>
              <th scope="col">Duration</th>
              <th scope="col">Details</th>
            </tr>
          </thead>
          <tbody>
            {history.data.items.map((run) => (
              <tr key={run.id}>
                <td data-label="Started">{formatDateTime(run.started_at)}</td>
                <td data-label="Result">
                  <RunStatusBadge status={run.status} />
                  {retryLabel(run.attempt) && (
                    <span className="muted small"> {retryLabel(run.attempt)}</span>
                  )}
                </td>
                <td data-label="Duration">
                  {run.duration_ms === null ? "—" : `${formatCount(run.duration_ms)} ms`}
                </td>
                <td data-label="Details" className="break">
                  {run.status === "failed" ? (
                    <span>
                      {run.failure_category && (
                        <strong>{FAILURE_LABELS[run.failure_category]}: </strong>
                      )}
                      {run.error_message}
                      {run.error_code && <span className="muted"> ({run.error_code})</span>}
                      {retryOutcome(run, formatDateTime) && (
                        <span className="muted small retry-note">
                          {retryOutcome(run, formatDateTime)}
                        </span>
                      )}
                    </span>
                  ) : run.observation_id ? (
                    <Link href={`/observations/${run.observation_id}`}>
                      {run.not_modified
                        ? "Not modified (HTTP 304) · "
                        : run.http_status_code
                          ? `HTTP ${run.http_status_code} · `
                          : ""}
                      View text
                    </Link>
                  ) : (
                    "—"
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <Pagination {...history.data} onChange={history.setOffset} />
    </>
  );
}

function VersionsList({ monitor, version }: { monitor: Monitor; version: number }) {
  const history = useHistory<ObservationSummary>(`/monitors/${monitor.id}/observations`, version);
  if (history.loading) return <Loading />;
  if (history.error || !history.data)
    return <ErrorState message={history.error ?? "No data"} onRetry={history.reload} />;
  if (history.data.total === 0)
    return <p className="muted">No saved versions yet. The first successful check saves one.</p>;
  return (
    <>
      <p className="muted small">
        A version is saved for the baseline and for every change (unchanged checks save nothing
        new).
      </p>
      <ul className="history-list">
        {history.data.items.map((obs) => (
          <li key={obs.id}>
            <Link href={`/observations/${obs.id}`}>{formatDateTime(obs.fetched_at)}</Link>
            <span className="muted">
              {formatCount(obs.text_length)} characters
              {obs.text_truncated && " (cut at the size limit)"}
              {obs.url_revision !== monitor.url_revision && ` · ${olderVersionNote(obs, monitor)}`}
            </span>
          </li>
        ))}
      </ul>
      <Pagination {...history.data} onChange={history.setOffset} />
    </>
  );
}

/** Why a version is not compared with the monitor's current text. */
export function olderVersionNote(obs: ObservationSummary, monitor: Monitor): string {
  if (obs.requested_url !== monitor.url) return "previous URL";
  if (
    obs.extraction_mode !== monitor.extraction_mode ||
    obs.extraction_expression !== monitor.extraction_expression
  )
    return `different selection (${describeWatch(obs.extraction_mode, obs.extraction_expression)})`;
  return "before a settings change";
}
