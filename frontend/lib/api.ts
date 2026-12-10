// Small typed wrapper around fetch for calling the backend through /api.
// All calls are same-origin: the browser never talks to the backend directly.

import type { FieldError } from "@/types/api";

export class ApiError extends Error {
  constructor(
    public readonly status: number,
    message: string,
    public readonly code: string | null = null,
    public readonly fieldErrors: FieldError[] = [],
  ) {
    super(message);
    this.name = "ApiError";
  }

  /** The message for one form field, if the backend reported one. */
  fieldMessage(field: string): string | undefined {
    return this.fieldErrors.find((error) => error.field === field)?.message;
  }
}

/** Turn any thrown value into a message that is safe and useful to show. */
export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    // "Invalid request" alone is unhelpful; include the backend's per-field reasons.
    const details = error.fieldErrors.map((e) => `${e.field}: ${e.message}`);
    return details.length ? `${error.message} (${details.join("; ")})` : error.message;
  }
  if (error instanceof TypeError) return "Could not reach the server. Is it running?";
  return "Something went wrong.";
}

function isFieldError(value: unknown): value is FieldError {
  return (
    typeof value === "object" &&
    value !== null &&
    typeof (value as FieldError).field === "string" &&
    typeof (value as FieldError).message === "string"
  );
}

async function toApiError(response: Response): Promise<ApiError> {
  let message = `Request failed (${response.status})`;
  let code: string | null = null;
  let fieldErrors: FieldError[] = [];
  try {
    const body: unknown = await response.json();
    if (body && typeof body === "object") {
      const { detail, code: bodyCode, errors } = body as Record<string, unknown>;
      if (typeof detail === "string") message = detail;
      if (typeof bodyCode === "string") code = bodyCode;
      if (Array.isArray(errors)) fieldErrors = errors.filter(isFieldError);
    }
  } catch {
    // Non-JSON error body (e.g. the proxy could not reach the backend).
  }
  return new ApiError(response.status, message, code, fieldErrors);
}

async function request<T>(
  method: string,
  path: string,
  body?: unknown,
  signal?: AbortSignal,
): Promise<T> {
  const headers: Record<string, string> = { accept: "application/json" };
  if (body !== undefined) headers["content-type"] = "application/json";
  const response = await fetch(`/api${path}`, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
    cache: "no-store",
    signal,
  });
  if (!response.ok) throw await toApiError(response);
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

export function apiGet<T>(path: string, signal?: AbortSignal): Promise<T> {
  return request<T>("GET", path, undefined, signal);
}

export function apiPost<T>(path: string, body?: unknown): Promise<T> {
  return request<T>("POST", path, body);
}

export function apiPatch<T>(path: string, body: unknown): Promise<T> {
  return request<T>("PATCH", path, body);
}

export function apiDelete(path: string): Promise<void> {
  return request<void>("DELETE", path);
}
