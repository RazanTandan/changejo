"use client";

// The result of POST /monitors/preview: what a monitor with these settings
// would compare. Page text is untrusted: shown only as React text.

import { Notice, TextBlock } from "@/components/ui";
import { describeWatch, isJson, needsExpression } from "@/lib/extraction";
import { formatCount } from "@/lib/format";
import type { PreviewResponse } from "@/types/api";

export function PreviewResult({ result }: { result: PreviewResponse }) {
  const selecting = needsExpression(result.extraction_mode);
  const json = isJson(result.extraction_mode);
  return (
    <div className="card stack">
      <h2>Preview</h2>
      <dl className="facts">
        {!json && (
          <>
            <dt>Page title</dt>
            <dd>{result.title ?? <span className="muted">(none)</span>}</dd>
          </>
        )}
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
        <dt>Watching</dt>
        <dd className="break">
          {describeWatch(result.extraction_mode, result.extraction_expression)}
        </dd>
        {selecting && result.match_count !== null && (
          <>
            <dt>Matches</dt>
            <dd>{formatCount(result.match_count)}</dd>
          </>
        )}
        <dt>Text</dt>
        <dd>{formatCount(result.text_length)} characters</dd>
      </dl>
      {result.warnings.map((warning) => (
        <Notice key={warning} tone="warning">
          {warning}
        </Notice>
      ))}
      <h3>Text that will be monitored</h3>
      {result.text ? (
        <TextBlock text={result.text} label={json ? "Extracted JSON" : "Extracted page text"} />
      ) : (
        <p className="muted">(no text)</p>
      )}
      {result.text_preview_truncated && (
        <p className="muted small">
          Showing the first {formatCount(result.text.length)} of {formatCount(result.text_length)}{" "}
          characters.
        </p>
      )}
    </div>
  );
}
