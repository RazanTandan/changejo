"use client";

// Small shared UI pieces: status badges, loading/error/empty states, pagination,
// and a plain-text block for untrusted page text.

import type { ReactNode } from "react";

import type { CheckRunStatus, Monitor, MonitorStatus } from "@/types/api";

const MONITOR_STATUS: Record<MonitorStatus, { label: string; tone: string }> = {
  pending: { label: "Pending", tone: "neutral" },
  unchanged: { label: "Unchanged", tone: "ok" },
  changed: { label: "Changed", tone: "changed" },
  failed: { label: "Failed", tone: "error" },
};

const RUN_STATUS: Record<CheckRunStatus, { label: string; tone: string }> = {
  running: { label: "Running", tone: "neutral" },
  baseline: { label: "Baseline", tone: "info" },
  unchanged: { label: "Unchanged", tone: "ok" },
  changed: { label: "Changed", tone: "changed" },
  failed: { label: "Failed", tone: "error" },
};

export function MonitorStatusBadge({ monitor }: { monitor: Pick<Monitor, "last_status"> }) {
  const status = MONITOR_STATUS[monitor.last_status] ?? MONITOR_STATUS.pending;
  return <span className={`badge badge-${status.tone}`}>{status.label}</span>;
}

export function RunStatusBadge({ status }: { status: CheckRunStatus }) {
  const info = RUN_STATUS[status] ?? RUN_STATUS.running;
  return <span className={`badge badge-${info.tone}`}>{info.label}</span>;
}

export function ActiveBadge({ active }: { active: boolean }) {
  return active ? (
    <span className="badge badge-outline">Active</span>
  ) : (
    <span className="badge badge-paused">Paused</span>
  );
}

export function Loading({ label = "Loading…" }: { label?: string }) {
  return (
    <p className="muted" role="status">
      {label}
    </p>
  );
}

export function ErrorState({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <div className="notice notice-error" role="alert">
      <p>{message}</p>
      {onRetry && (
        <button type="button" onClick={onRetry}>
          Retry
        </button>
      )}
    </div>
  );
}

export function Notice({
  tone = "info",
  children,
}: {
  tone?: "info" | "warning" | "error" | "ok";
  children: ReactNode;
}) {
  return (
    <div className={`notice notice-${tone}`} role={tone === "error" ? "alert" : undefined}>
      {children}
    </div>
  );
}

/** Untrusted text from a website, shown exactly as text (never as HTML). */
export function TextBlock({ text, label }: { text: string; label: string }) {
  return (
    <pre className="text-block" tabIndex={0} aria-label={label}>
      {text || "(no text)"}
    </pre>
  );
}

export function Pagination({
  total,
  limit,
  offset,
  onChange,
}: {
  total: number;
  limit: number;
  offset: number;
  onChange: (offset: number) => void;
}) {
  if (total <= limit) return null;
  const first = offset + 1;
  const last = Math.min(offset + limit, total);
  return (
    <nav className="pagination" aria-label="Pages">
      <button type="button" disabled={offset === 0} onClick={() => onChange(offset - limit)}>
        Newer
      </button>
      <span className="muted">
        {first}–{last} of {total}
      </span>
      <button type="button" disabled={last >= total} onClick={() => onChange(offset + limit)}>
        Older
      </button>
    </nav>
  );
}

/** Shown when a background refresh failed but earlier data is still on screen. */
export function StaleNotice({ error }: { error: string }) {
  return (
    <Notice tone="warning">
      Could not refresh ({error}). Showing the last loaded data; retrying automatically.
    </Notice>
  );
}
