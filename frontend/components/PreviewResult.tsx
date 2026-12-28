"use client";

// The result of POST /monitors/preview: what a monitor with these settings
// would compare. Page text is untrusted: shown only as React text.

import { Notice, TextBlock } from "@/components/ui";
import { describeRule, describeWatch, isJson, needsExpression } from "@/lib/extraction";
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
        {result.ignore_rules.length > 0 && (
          <>
            <dt>Ignore rules</dt>
            <dd>
              <ul className="plain-list">
                {result.ignore_rules.map((rule) => (
                  <li key={`${rule.kind}:${rule.expression}`} className="break">
                    {describeRule(rule)}{" "}
                    <span className="muted">
                      — removes {formatCount(rule.match_count)} {json ? "value" : "element"}
                      {rule.match_count === 1 ? "" : "s"}
                    </span>
                  </li>
                ))}
              </ul>
            </dd>
          </>
        )}
        {result.ignore_case && (
          <>
            <dt>Letter case</dt>
            <dd>ignored (compared in lower case)</dd>
          </>
        )}
      </dl>
      {result.warnings.map((warning) => (
        <Notice key={warning} tone="warning">
          {warning}
        </Notice>
      ))}
      {result.raw_text !== null && (
        <details className="card">
          <summary>
            {json ? "The response as received" : "The text before the standard clean-up"} (
            {formatCount(result.raw_text_length)} characters)
          </summary>
          <p className="muted small">
            {json
              ? "Below it is written as canonical JSON: keys sorted, two-space indentation, arrays in their order. Values and types are never changed."
              : "Below it is cleaned up: line endings, non-breaking and repeated spaces, invisible characters and extra blank lines are made uniform. Words, numbers, dates, prices, punctuation and line order are never changed."}
          </p>
          <TextBlock
            text={result.raw_text}
            label={json ? "Response as received" : "Text before clean-up"}
          />
        </details>
      )}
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
      {result.comparison_text !== null && (
        <>
          <h3>Text that will be compared</h3>
          <p className="muted small">
            The text above
            {result.ignore_rules.length > 0 && " without what the ignore rules remove"}
            {result.ignore_case && ", in lower case"} ({formatCount(result.comparison_text_length)}{" "}
            characters). Only this is compared
            {result.ignore_rules.length > 0 &&
              ", so changes in the removed parts are never reported"}
            {result.ignore_case && "; a change of letter case alone is not a change"}.
          </p>
          {result.comparison_text ? (
            <TextBlock text={result.comparison_text} label="Compared text" />
          ) : (
            <p className="muted">(nothing left)</p>
          )}
        </>
      )}
    </div>
  );
}
