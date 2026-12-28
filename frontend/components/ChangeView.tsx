"use client";

import Link from "next/link";
import { use } from "react";

import { DiffView } from "@/components/DiffView";
import { JsonDiffView } from "@/components/JsonDiffView";
import { safeHref, type IdParams } from "@/components/MonitorDetail";
import { ErrorState, Loading, Notice, TextBlock } from "@/components/ui";
import { summaryParts } from "@/lib/diff";
import { describeRule, describeWatch, isJson } from "@/lib/extraction";
import { formatCount, formatDateTime } from "@/lib/format";
import { useApi } from "@/lib/useApi";
import type { ChangeDetail, Observation } from "@/types/api";

const VALID_ID = /^[1-9]\d{0,15}$/;

export function ChangePage({ params }: { params: IdParams }) {
  const { id } = use(params);
  return <ChangeView id={id} />;
}

export function ObservationPage({ params }: { params: IdParams }) {
  const { id } = use(params);
  return <ObservationView id={id} />;
}

export function ChangeView({ id }: { id: string }) {
  const valid = VALID_ID.test(id);
  const change = useApi<ChangeDetail>(valid ? `/changes/${id}` : null);
  if (!valid) return <Missing what="Change" />;
  if (change.loading) return <Loading label="Loading change…" />;
  if (change.notFound) return <Missing what="Change" />;
  if (change.error || !change.data)
    return <ErrorState message={change.error ?? "No data"} onRetry={change.reload} />;

  const c = change.data;
  const href = safeHref(c.monitor_url);
  const ignored = c.current_observation.ignore_rules.reduce(
    (sum, rule) => sum + rule.match_count,
    0,
  );
  const listed = (c.paths_added ?? 0) + (c.paths_removed ?? 0) + (c.paths_changed ?? 0);
  return (
    <div className="stack">
      <p>
        <Link href={`/monitors/${c.monitor_id}`}>← {c.monitor_name}</Link>
      </p>
      <h1>Change detected {formatDateTime(c.created_at)}</h1>
      <dl className="facts card">
        <dt>Page</dt>
        <dd className="break">
          {href ? (
            <a href={href} target="_blank" rel="noopener noreferrer">
              {c.monitor_url}
            </a>
          ) : (
            c.monitor_url
          )}
        </dd>
        {c.current_observation.requested_url !== c.monitor_url && (
          <>
            <dt>Checked URL</dt>
            <dd className="break">
              {c.current_observation.requested_url}{" "}
              <span className="muted">(the monitor’s URL was changed since)</span>
            </dd>
          </>
        )}
        <dt>Previous version</dt>
        <dd>
          <VersionLink observation={c.previous_observation} />
        </dd>
        <dt>Current version</dt>
        <dd>
          <VersionLink observation={c.current_observation} />
        </dd>
        <dt>Summary</dt>
        <dd>
          {summaryParts(c).join(" · ")}
          {ignored > 0 &&
            ` · ${formatCount(ignored)} part${ignored === 1 ? "" : "s"} ignored by rules`}
          {(c.diff_truncated || c.json_diff?.truncated) && " · diff cut off"}
        </dd>
      </dl>
      <Diagnostics change={c} />
      {c.diff_approximate && (
        <Notice tone="info">
          This change was too large to compare line by line, so the changed block is shown as
          replaced as a whole.
        </Notice>
      )}
      {c.diff_truncated && (
        <Notice tone="info">
          The diff is too large to show in full; it is cut off below. The full previous and current
          text is available further down.
        </Notice>
      )}
      {c.json_diff && (
        <>
          <h2>What changed in the data</h2>
          <JsonDiffView
            diff={c.json_diff}
            total={listed}
            selected={c.current_observation.extraction_mode === "json_path"}
          />
        </>
      )}
      <h2>{c.json_diff ? "Line by line" : "What changed"}</h2>
      {c.current_observation.ignore_case && (
        <Notice tone="info">
          This monitor ignores letter case, so the changes are shown in lower case. The full text
          below keeps its letters as they were.
        </Notice>
      )}
      <p className="muted small">
        <span className="count-added">+ added lines</span> ·{" "}
        <span className="count-removed">− removed lines</span> · unmarked lines are unchanged
        context.
      </p>
      <DiffView diff={c.diff_text} />
      <h2>Full text</h2>
      <FullText label="Previous version" observation={c.previous_observation} />
      <FullText label="Current version" observation={c.current_observation} />
    </div>
  );
}

function VersionLink({ observation }: { observation: Observation }) {
  return (
    <>
      <Link href={`/observations/${observation.id}`}>{formatDateTime(observation.fetched_at)}</Link>
      {observation.text_truncated && (
        <span className="muted"> (text cut at the configured size limit)</span>
      )}
    </>
  );
}

const FORMATS: Record<string, string> = {
  "text-1": "page text after the standard clean-up (text-1)",
  "json-1": "canonical JSON (json-1)",
};

/** How the two versions were made and compared: everything needed to judge
 * whether the change is real or caused by the settings. */
function Diagnostics({ change }: { change: ChangeDetail }) {
  const current = change.current_observation;
  const previous = change.previous_observation;
  const unit = isJson(current.extraction_mode) ? "value" : "element";
  return (
    <details className="card diagnostics">
      <summary>How this change was found</summary>
      <dl className="facts">
        <dt>Watched</dt>
        <dd className="break">
          {describeWatch(current.extraction_mode, current.extraction_expression)}
          {current.match_count !== null && (
            <span className="muted">
              {" "}
              — {formatCount(previous.match_count ?? 0)} → {formatCount(current.match_count)} match
              {current.match_count === 1 ? "" : "es"}
            </span>
          )}
        </dd>
        <dt>Settings</dt>
        <dd>
          version {current.settings_version}
          <span className="muted"> (both versions were made with it)</span>
        </dd>
        <dt>Compared</dt>
        <dd>{FORMATS[current.comparison_format] ?? current.comparison_format}</dd>
        <dt>Ignore rules</dt>
        <dd>
          {current.ignore_rules.length === 0 ? (
            "none"
          ) : (
            <ul className="plain-list">
              {current.ignore_rules.map((rule, index) => {
                const before = previous.ignore_rules[index]?.match_count ?? 0;
                return (
                  <li key={`${rule.kind}:${rule.expression}`} className="break">
                    {describeRule(rule)}{" "}
                    <span className="muted">
                      — removed {formatCount(rule.match_count)} {unit}
                      {rule.match_count === 1 ? "" : "s"} now, {formatCount(before)} before
                    </span>
                  </li>
                );
              })}
            </ul>
          )}
        </dd>
        <dt>Letter case</dt>
        <dd>{current.ignore_case ? "ignored (compared in lower case)" : "counts"}</dd>
        <dt>Diff</dt>
        <dd>
          {change.diff_format === "json-1"
            ? "line by line and by JSON path"
            : "line by line, changed words highlighted"}
          {change.diff_truncated && " · cut off (too large to show in full)"}
          {change.diff_approximate && " · approximate (too large to match line by line)"}
        </dd>
      </dl>
    </details>
  );
}

function FullText({ label, observation }: { label: string; observation: Observation }) {
  return (
    <details className="card">
      <summary>
        {label} ({formatCount(observation.extracted_text.length)} characters)
      </summary>
      <TextBlock text={observation.extracted_text} label={`${label} text`} />
    </details>
  );
}

export function ObservationView({ id }: { id: string }) {
  const valid = VALID_ID.test(id);
  const observation = useApi<Observation>(valid ? `/observations/${id}` : null);
  if (!valid) return <Missing what="Saved version" />;
  if (observation.loading) return <Loading label="Loading saved version…" />;
  if (observation.notFound) return <Missing what="Saved version" />;
  if (observation.error || !observation.data)
    return <ErrorState message={observation.error ?? "No data"} onRetry={observation.reload} />;

  const o = observation.data;
  return (
    <div className="stack">
      <p>
        <Link href={`/monitors/${o.monitor_id}`}>← Back to monitor</Link>
      </p>
      <h1>Saved version from {formatDateTime(o.fetched_at)}</h1>
      <dl className="facts card">
        <dt>Requested URL</dt>
        <dd className="break">{o.requested_url}</dd>
        <dt>Final URL</dt>
        <dd className="break">{o.final_url}</dd>
        <dt>Response</dt>
        <dd>
          HTTP {o.http_status_code}, {o.content_type ?? "unknown type"}
        </dd>
        <dt>Watched</dt>
        <dd className="break">{describeWatch(o.extraction_mode, o.extraction_expression)}</dd>
        <dt>Settings</dt>
        <dd>
          version {o.settings_version} · {FORMATS[o.comparison_format] ?? o.comparison_format}
        </dd>
        {o.match_count !== null && (
          <>
            <dt>Matches</dt>
            <dd>{formatCount(o.match_count)}</dd>
          </>
        )}
        <dt>Text</dt>
        <dd>
          {formatCount(o.text_length)} characters
          {o.text_truncated && " (cut at the configured size limit)"}
        </dd>
        {o.ignore_rules.length > 0 && (
          <>
            <dt>Ignore rules</dt>
            <dd>
              <ul className="plain-list">
                {o.ignore_rules.map((rule) => (
                  <li key={`${rule.kind}:${rule.expression}`} className="break">
                    {describeRule(rule)}{" "}
                    <span className="muted">
                      — removed {formatCount(rule.match_count)}{" "}
                      {isJson(o.extraction_mode) ? "value" : "element"}
                      {rule.match_count === 1 ? "" : "s"}
                    </span>
                  </li>
                ))}
              </ul>
            </dd>
          </>
        )}
        {o.ignore_case && (
          <>
            <dt>Letter case</dt>
            <dd>ignored (compared in lower case)</dd>
          </>
        )}
        <dt>Fingerprint</dt>
        <dd className="mono break">{o.content_hash}</dd>
      </dl>
      <TextBlock text={o.extracted_text} label="Saved page text" />
      {o.comparison_text !== null && (
        <details className="card">
          <summary>
            What was compared ({formatCount(o.comparison_text.length)} characters
            {o.ignore_rules.length > 0 && ", without what the ignore rules removed"}
            {o.ignore_case && ", in lower case"})
          </summary>
          <TextBlock text={o.comparison_text} label="Compared text" />
        </details>
      )}
    </div>
  );
}

function Missing({ what }: { what: string }) {
  return (
    <div className="empty">
      <h1>{what} not found</h1>
      <p className="muted">It may have been deleted with its monitor.</p>
      <Link href="/">Back to monitors</Link>
    </div>
  );
}
