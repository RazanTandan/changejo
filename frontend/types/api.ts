// Response shapes returned by the backend API (via the /api proxy).
// Keep in sync with backend/app/api/schemas/.
//
// Page text, titles, URLs, and diffs come from monitored websites: they are
// untrusted. Render them only as React text (never as HTML).

export interface HealthResponse {
  status: string;
  database: string;
}

export interface NotificationSettings {
  telegram_configured: boolean;
  /** Messages include a link to the change page (APP_PUBLIC_BASE_URL is set). */
  change_links_enabled: boolean;
}

export interface PublicConfig {
  min_check_interval_seconds: number;
  max_check_interval_seconds: number;
  scheduler_enabled: boolean;
  scheduler_poll_interval_seconds: number;
  /** Extraction modes this backend supports (V2). */
  extraction_modes: ExtractionMode[];
  extraction_timeout_seconds: number;
  extraction_max_matches: number;
  /** Retries of one scheduled check after temporary failures (V2). */
  max_retries: number;
  fetch_host_spacing_seconds: number;
}

export interface FieldError {
  field: string;
  message: string;
}

export interface ApiErrorBody {
  detail: unknown;
  code?: unknown;
  errors?: unknown;
}

export type MonitorStatus = "pending" | "unchanged" | "changed" | "failed";
export type CheckRunStatus = "running" | "baseline" | "unchanged" | "changed" | "failed";
/** Which part of the response a monitor compares (V2). */
export type ExtractionMode =
  "html_full_page" | "html_css_selector" | "html_xpath" | "json_full" | "json_path";

/** A part of the watched content left out of the comparison (V3). */
export type IgnoreRuleKind = "css" | "xpath" | "jsonpath";

export interface IgnoreRule {
  kind: IgnoreRuleKind;
  expression: string;
}

export interface IgnoreRuleResult extends IgnoreRule {
  /** Elements/values this rule removed inside the watched part. */
  match_count: number;
}

export interface Monitor {
  id: number;
  name: string;
  url: string;
  url_revision: number;
  extraction_mode: ExtractionMode;
  extraction_expression: string | null;
  check_interval_seconds: number;
  is_active: boolean;
  created_at: string;
  updated_at: string;
  next_check_at: string | null;
  last_attempt_at: string | null;
  last_success_at: string | null;
  last_status: MonitorStatus;
  last_error: string | null;
  /** Retries done for the current scheduled check (V2); then next_check_at is the retry. */
  retry_attempt: number;
  /** V3: the current settings version, its ignore rules and options. */
  settings_version: number | null;
  ignore_rules: IgnoreRule[];
  /** Compare without letter case (web pages only). */
  ignore_case: boolean;
}

export interface Page<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}

export interface PreviewResponse {
  requested_url: string;
  final_url: string;
  redirect_count: number;
  status_code: number;
  content_type: string | null;
  title: string | null;
  text: string;
  text_length: number;
  text_preview_truncated: boolean;
  text_truncated_by_limit: boolean;
  content_hash: string;
  extraction_mode: ExtractionMode;
  extraction_expression: string | null;
  /** Elements/values matched (0 is shown with a warning); null for the whole page. */
  match_count: number | null;
  /** V3: what each ignore rule removed, and the text that would be compared
   * (null when it is the same as text). Untrusted: display as plain text. */
  ignore_rules: IgnoreRuleResult[];
  ignore_case: boolean;
  comparison_text: string | null;
  comparison_text_length: number;
  /** The text before the standard normalization (web pages) or the response
   * as received (JSON); null when the same as text. Untrusted: plain text. */
  raw_text: string | null;
  raw_text_length: number;
  warnings: string[];
}

export interface CheckRun {
  id: number;
  monitor_id: number;
  started_at: string;
  finished_at: string | null;
  status: CheckRunStatus;
  http_status_code: number | null;
  duration_ms: number | null;
  error_code: string | null;
  error_message: string | null;
  observation_id: number | null;
  /** V2: 1 for a scheduled check, 2 and 3 for its retries. */
  attempt: number;
  /** V2: the website answered 304 (nothing changed, nothing downloaded). */
  not_modified: boolean;
  retry_after_seconds: number | null;
  retry_at: string | null;
  failure_category: FailureCategory | null;
  temporary_failure: boolean | null;
  /** V3: the settings version of the text this check saved or confirmed. */
  settings_version: number | null;
  /** V3: for a baseline, why nothing was compared. */
  baseline_reason: BaselineReason | null;
}

export type BaselineReason = "first_check" | "new_url" | "new_settings" | "new_text_rules";

/** One version of a monitor's comparison settings (V3); versions never change. */
export interface SettingsVersion {
  version: number;
  created_at: string;
  extraction_mode: ExtractionMode;
  extraction_expression: string | null;
  ignore_rules: IgnoreRule[];
  ignore_case: boolean;
  /** Saved texts made with these settings. */
  saved_versions: number;
}

export type FailureCategory =
  | "dns"
  | "connection"
  | "timeout"
  | "tls"
  | "blocked"
  | "redirect"
  | "rate_limited"
  | "server_error"
  | "client_error"
  | "invalid_response"
  | "too_large"
  | "content_type"
  | "invalid_json"
  | "invalid_expression"
  | "all_ignored"
  | "no_matches"
  | "extraction"
  | "interrupted"
  | "settings_changed"
  | "internal";

export interface ObservationSummary {
  id: number;
  monitor_id: number;
  url_revision: number;
  fetched_at: string;
  requested_url: string;
  final_url: string;
  http_status_code: number;
  content_type: string | null;
  content_hash: string;
  text_length: number;
  text_truncated: boolean;
  response_bytes: number | null;
  extractor_version: string | null;
  extraction_mode: ExtractionMode;
  extraction_expression: string | null;
  match_count: number | null;
  // V3: the monitor's settings version that produced this text, and the
  // rules that made the compared text ("text-1", "json-1").
  settings_version: number;
  comparison_format: string;
}

export interface Observation extends ObservationSummary {
  extracted_text: string;
  // What was compared, when it differs from extracted_text; null: the
  // extracted text itself was compared. Untrusted: display as plain text.
  comparison_text: string | null;
  /** The settings version's ignore rules and what each removed from this text. */
  ignore_rules: IgnoreRuleResult[];
  /** Letter case was ignored: the compared text is in lower case. */
  ignore_case: boolean;
}

export interface ChangeSummary {
  id: number;
  monitor_id: number;
  created_at: string;
  previous_observation_id: number;
  current_observation_id: number;
  added_lines: number;
  removed_lines: number;
  diff_truncated: boolean;
  diff_approximate: boolean;
  /** V3: "unified-1" (line diff only) or "json-1" (also a structural JSON
   * diff); then the counts of changed paths, else null. */
  diff_format: "unified-1" | "json-1";
  paths_added: number | null;
  paths_removed: number | null;
  paths_changed: number | null;
}

export interface JsonChange {
  op: "changed" | "added" | "removed";
  path: string;
  /** Canonical JSON text, possibly cut (ending in "…"). Untrusted: plain text. */
  old: string | null;
  new: string | null;
}

export interface JsonDiff {
  changes: JsonChange[];
  truncated: boolean;
  approximate: boolean;
}

export interface ChangeDetail extends ChangeSummary {
  monitor_name: string;
  monitor_url: string;
  diff_text: string;
  json_diff: JsonDiff | null;
  previous_observation: Observation;
  current_observation: Observation;
}
