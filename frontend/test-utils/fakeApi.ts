// Test helper: a fake backend behind the /api proxy, routed by method + path.

import { vi } from "vitest";

type Handler = (body: unknown) => Response | Promise<Response>;

export function fakeApi(routes: Record<string, Handler>) {
  const calls: { method: string; path: string; body: unknown }[] = [];
  const fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input.toString();
    const method = init?.method ?? "GET";
    const path = url.replace(/^\/api/, "");
    const body = typeof init?.body === "string" ? JSON.parse(init.body) : undefined;
    calls.push({ method, path, body });
    const handler = routes[`${method} ${path}`] ?? routes[`${method} ${path.split("?")[0]}`];
    if (!handler) return Response.json({ detail: "Not found", code: "not_found" }, { status: 404 });
    return handler(body);
  });
  vi.stubGlobal("fetch", fetch);
  return { fetch, calls };
}

export function json(body: unknown, status = 200): Response {
  return Response.json(body, { status });
}

export const CONFIG = {
  min_check_interval_seconds: 300,
  max_check_interval_seconds: 604_800,
  scheduler_enabled: true,
  scheduler_poll_interval_seconds: 30,
  extraction_modes: ["html_full_page", "html_css_selector", "html_xpath", "json_full", "json_path"],
  extraction_timeout_seconds: 10,
  extraction_max_matches: 1000,
  max_retries: 2,
  fetch_host_spacing_seconds: 2,
};

export function monitor(overrides: Record<string, unknown> = {}) {
  return {
    id: 1,
    name: "News",
    url: "https://example.com/news",
    url_revision: 1,
    extraction_mode: "html_full_page",
    extraction_expression: null,
    check_interval_seconds: 3600,
    is_active: true,
    created_at: "2026-12-10T10:00:00Z",
    updated_at: "2026-12-10T10:00:00Z",
    next_check_at: "2026-12-10T13:00:00Z",
    last_attempt_at: "2026-12-10T12:00:00Z",
    last_success_at: "2026-12-10T12:00:00Z",
    last_status: "unchanged",
    last_error: null,
    retry_attempt: 0,
    settings_version: 1,
    ignore_rules: [],
    ignore_case: false,
    ...overrides,
  };
}

export function page<T>(items: T[]) {
  return { items, total: items.length, limit: 50, offset: 0 };
}
