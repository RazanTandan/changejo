/**
 * Server-side proxy: browser -> Next.js (/api/...) -> FastAPI backend.
 *
 * Why: the backend has no authentication, so it is never exposed to the
 * browser directly. Only this Next.js server talks to it. The proxy forwards
 * the method, path, query string, JSON body, and a small allow-list of headers.
 * It never fetches monitored webpages; only the backend does that.
 */

import type { NextRequest } from "next/server";

// Server-only variable (no NEXT_PUBLIC_ prefix), read at request time.
const BACKEND_URL = process.env.BACKEND_INTERNAL_URL ?? "http://127.0.0.1:8000";

const MAX_REQUEST_BODY_BYTES = 1024 * 1024; // 1 MiB; API payloads are small JSON
const FORWARDED_REQUEST_HEADERS = ["content-type", "accept"];
const FORWARDED_RESPONSE_HEADERS = ["content-type"];

type Context = { params: Promise<{ path: string[] }> };

function errorResponse(status: number, detail: string): Response {
  return Response.json({ detail }, { status });
}

async function proxy(request: NextRequest, context: Context): Promise<Response> {
  const { path } = await context.params;

  // Reject dot segments so the proxied path can never climb out of /api.
  if (path.some((segment) => segment === "." || segment === "..")) {
    return errorResponse(400, "Invalid path");
  }

  const target = new URL(
    `/api/${path.map(encodeURIComponent).join("/")}${request.nextUrl.search}`,
    BACKEND_URL,
  );

  const headers = new Headers();
  for (const name of FORWARDED_REQUEST_HEADERS) {
    const value = request.headers.get(name);
    if (value) headers.set(name, value);
  }

  let body: ArrayBuffer | undefined;
  if (request.method !== "GET" && request.method !== "HEAD") {
    body = await request.arrayBuffer();
    if (body.byteLength > MAX_REQUEST_BODY_BYTES) {
      return errorResponse(413, "Request body too large");
    }
  }

  let upstream: Response;
  try {
    upstream = await fetch(target, {
      method: request.method,
      headers,
      body,
      redirect: "manual",
      cache: "no-store",
    });
  } catch {
    // Do not leak the internal backend address or error details to the browser.
    console.error(`[api-proxy] backend unreachable for ${request.method} /api/${path.join("/")}`);
    return errorResponse(502, "Backend unavailable");
  }

  const responseHeaders = new Headers();
  for (const name of FORWARDED_RESPONSE_HEADERS) {
    const value = upstream.headers.get(name);
    if (value) responseHeaders.set(name, value);
  }
  responseHeaders.set("cache-control", "no-store");

  return new Response(upstream.body, {
    status: upstream.status,
    headers: responseHeaders,
  });
}

export const GET = proxy;
export const POST = proxy;
export const PUT = proxy;
export const PATCH = proxy;
export const DELETE = proxy;
