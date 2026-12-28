"use client";

import Link from "next/link";

import {
  ActiveBadge,
  ErrorState,
  Loading,
  MonitorStatusBadge,
  Notice,
  StaleNotice,
} from "@/components/ui";
import { formatDateTime, formatInterval, formatRelative, truncateMiddle } from "@/lib/format";
import { useApi, useNow } from "@/lib/useApi";
import type { Monitor, Page, PublicConfig } from "@/types/api";

const REFRESH_MS = 15_000;

export function MonitorList() {
  const monitors = useApi<Page<Monitor>>("/monitors?limit=500", { pollMs: REFRESH_MS });
  const config = useApi<PublicConfig>("/config");
  const now = useNow();

  if (monitors.loading) return <Loading label="Loading monitors…" />;
  if (!monitors.data) {
    return (
      <ErrorState
        message={`Could not load monitors: ${monitors.error ?? "no data"}`}
        onRetry={monitors.reload}
      />
    );
  }

  const items = monitors.data.items;
  return (
    <>
      {monitors.error && <StaleNotice error={monitors.error} />}
      {config.data && !config.data.scheduler_enabled && (
        <Notice tone="warning">
          Automatic checks are turned off (<code>APP_SCHEDULER_ENABLED=false</code>). Monitors are
          only checked when you press “Check now”.
        </Notice>
      )}
      {items.length === 0 ? (
        <div className="empty">
          <h2>No monitors yet</h2>
          <p className="muted">
            Add a public webpage to watch. The first successful check saves its text as a baseline;
            after that you are shown exactly what changed.
          </p>
          <Link href="/monitors/new" className="button-link button-primary">
            Add your first monitor
          </Link>
        </div>
      ) : (
        <div className="table-wrap">
          <table className="monitor-table">
            <caption className="sr-only">Monitors</caption>
            <thead>
              <tr>
                <th scope="col">Monitor</th>
                <th scope="col">Status</th>
                <th scope="col">Last attempt</th>
                <th scope="col">Last success</th>
                <th scope="col">Next check</th>
                <th scope="col">Every</th>
              </tr>
            </thead>
            <tbody>
              {items.map((monitor) => (
                <tr key={monitor.id}>
                  <td data-label="Monitor">
                    {/* One wrapper, so the mobile card layout keeps name and URL together. */}
                    <div>
                      <Link href={`/monitors/${monitor.id}`} className="monitor-name">
                        {monitor.name}
                      </Link>
                      <span className="monitor-url" title={monitor.url}>
                        {truncateMiddle(monitor.url, 60)}
                      </span>
                    </div>
                  </td>
                  <td data-label="Status">
                    <span className="badges">
                      <MonitorStatusBadge monitor={monitor} />
                      {!monitor.is_active && <ActiveBadge active={false} />}
                    </span>
                  </td>
                  <td data-label="Last attempt">
                    <time
                      dateTime={monitor.last_attempt_at ?? undefined}
                      title={formatDateTime(monitor.last_attempt_at)}
                    >
                      {monitor.last_attempt_at
                        ? formatRelative(monitor.last_attempt_at, now)
                        : "Not yet"}
                    </time>
                  </td>
                  <td data-label="Last success">
                    <time
                      dateTime={monitor.last_success_at ?? undefined}
                      title={formatDateTime(monitor.last_success_at)}
                    >
                      {monitor.last_success_at
                        ? formatRelative(monitor.last_success_at, now)
                        : "Never"}
                    </time>
                  </td>
                  <td data-label="Next check">
                    {monitor.is_active ? (
                      <time
                        dateTime={monitor.next_check_at ?? undefined}
                        title={formatDateTime(monitor.next_check_at)}
                      >
                        {formatRelative(monitor.next_check_at, now)}
                        {monitor.retry_attempt > 0 && (
                          <span className="muted"> (retry {monitor.retry_attempt})</span>
                        )}
                      </time>
                    ) : (
                      <span className="muted">Paused</span>
                    )}
                  </td>
                  <td data-label="Every">{formatInterval(monitor.check_interval_seconds)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}
