// Response shapes returned by the backend API (via the /api proxy).

export interface HealthResponse {
  status: string;
  database: string;
}

export interface ApiErrorBody {
  detail: unknown;
}
