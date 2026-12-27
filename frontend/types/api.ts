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
}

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
}

export interface Observation extends ObservationSummary {
  extracted_text: string;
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
}

export interface ChangeDetail extends ChangeSummary {
  monitor_name: string;
  monitor_url: string;
  diff_text: string;
  previous_observation: Observation;
  current_observation: Observation;
}
