// Retries, conditional requests and failure kinds in plain words (V2).
// Backend rules: app/services/retry_policy.py.

import type { CheckRun, FailureCategory } from "@/types/api";

export const FAILURE_LABELS: Record<FailureCategory, string> = {
  dns: "Address lookup failed",
  connection: "Could not connect",
  timeout: "Timed out",
  tls: "Secure connection failed",
  blocked: "Address not allowed",
  redirect: "Redirect refused",
  rate_limited: "Too many requests (the website asked to slow down)",
  server_error: "Website error",
  client_error: "Page not available",
  invalid_response: "Invalid response",
  too_large: "Response too large",
  content_type: "Wrong kind of content",
  invalid_json: "Invalid JSON",
  invalid_expression: "Invalid expression",
  no_matches: "Nothing matched",
  all_ignored: "Everything ignored by the rules",
  extraction: "Could not read the selected part",
  interrupted: "Stopped (the backend was shutting down)",
  settings_changed: "Discarded (the settings changed)",
  internal: "Internal error",
};

/** "Retry 1", "Retry 2" for retries; null for a first attempt. */
export function retryLabel(attempt: number): string | null {
  return attempt > 1 ? `Retry ${attempt - 1}` : null;
}

/** What happens after a failed attempt, in one sentence (null if not failed). */
export function retryOutcome(run: CheckRun, format: (iso: string) => string): string | null {
  if (run.status !== "failed") return null;
  if (run.retry_at) {
    const asked =
      run.retry_after_seconds !== null
        ? ` (the website asked to wait ${run.retry_after_seconds} s)`
        : "";
    return `Will be retried at ${format(run.retry_at)}${asked}.`;
  }
  if (run.temporary_failure)
    return "No more retries for this check; the next regular check follows.";
  if (run.failure_category === "interrupted") return "Checked again as soon as the backend runs.";
  if (run.failure_category === "settings_changed") return null;
  return "Not retried: this kind of problem does not go away by asking again.";
}
