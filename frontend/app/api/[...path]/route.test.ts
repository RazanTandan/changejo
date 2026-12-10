import { NextRequest } from "next/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { DELETE, GET, POST } from "./route";

const BACKEND = "http://127.0.0.1:8000";

function ctx(...path: string[]) {
  return { params: Promise.resolve({ path }) };
}

let fetchMock: ReturnType<typeof vi.fn>;

beforeEach(() => {
  fetchMock = vi.fn(async () =>
    Response.json(
      { status: "ok" },
      { status: 200, headers: { "set-cookie": "tracking=1", "x-internal": "secret" } },
    ),
  );
  vi.stubGlobal("fetch", fetchMock);
  vi.spyOn(console, "error").mockImplementation(() => {});
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("API proxy", () => {
  it("forwards path and query string to the backend", async () => {
    const request = new NextRequest("http://127.0.0.1:3000/api/monitors?limit=5&offset=10");
    const response = await GET(request, ctx("monitors"));

    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ status: "ok" });
    const [target, init] = fetchMock.mock.calls[0];
    expect(String(target)).toBe(`${BACKEND}/api/monitors?limit=5&offset=10`);
    expect(init.method).toBe("GET");
    expect(init.redirect).toBe("manual");
  });

  it("forwards only allow-listed request headers", async () => {
    const request = new NextRequest("http://127.0.0.1:3000/api/health", {
      headers: {
        accept: "application/json",
        cookie: "session=abc",
        authorization: "Bearer token",
        "x-forwarded-for": "1.2.3.4",
      },
    });
    await GET(request, ctx("health"));

    const headers: Headers = fetchMock.mock.calls[0][1].headers;
    expect(headers.get("accept")).toBe("application/json");
    expect(headers.get("cookie")).toBeNull();
    expect(headers.get("authorization")).toBeNull();
    expect(headers.get("x-forwarded-for")).toBeNull();
  });

  it("returns only allow-listed response headers and disables caching", async () => {
    const response = await GET(new NextRequest("http://127.0.0.1:3000/api/health"), ctx("health"));

    expect(response.headers.get("content-type")).toContain("application/json");
    expect(response.headers.get("cache-control")).toBe("no-store");
    expect(response.headers.get("set-cookie")).toBeNull();
    expect(response.headers.get("x-internal")).toBeNull();
  });

  it("forwards a JSON body for POST", async () => {
    const body = JSON.stringify({ url: "https://example.com" });
    const request = new NextRequest("http://127.0.0.1:3000/api/monitors/preview", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body,
    });
    await POST(request, ctx("monitors", "preview"));

    const init = fetchMock.mock.calls[0][1];
    expect(init.method).toBe("POST");
    expect(new TextDecoder().decode(init.body)).toBe(body);
  });

  it.each([["."], [".."]])(
    "rejects the dot segment %s without contacting the backend",
    async (seg) => {
      const response = await GET(
        new NextRequest("http://127.0.0.1:3000/api/x"),
        ctx("monitors", seg, "secret"),
      );
      expect(response.status).toBe(400);
      expect(fetchMock).not.toHaveBeenCalled();
    },
  );

  it("percent-encodes path segments so they cannot inject extra path parts", async () => {
    await GET(new NextRequest("http://127.0.0.1:3000/api/x"), ctx("monitors", "a/../b?x=1"));
    expect(String(fetchMock.mock.calls[0][0])).toBe(`${BACKEND}/api/monitors/a%2F..%2Fb%3Fx%3D1`);
  });

  it("rejects bodies over 1 MiB without contacting the backend", async () => {
    const request = new NextRequest("http://127.0.0.1:3000/api/monitors", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: "x".repeat(1024 * 1024 + 1),
    });
    const response = await POST(request, ctx("monitors"));
    expect(response.status).toBe(413);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("returns a sanitized 502 when the backend is unreachable", async () => {
    fetchMock.mockRejectedValueOnce(new TypeError("connect ECONNREFUSED 127.0.0.1:8000"));
    const response = await DELETE(
      new NextRequest("http://127.0.0.1:3000/api/monitors/1", { method: "DELETE" }),
      ctx("monitors", "1"),
    );
    expect(response.status).toBe(502);
    const text = await response.text();
    expect(text).toBe(JSON.stringify({ detail: "Backend unavailable" }));
    expect(text).not.toContain("8000");
  });

  it("passes backend error statuses through unchanged", async () => {
    fetchMock.mockResolvedValueOnce(Response.json({ detail: "Not Found" }, { status: 404 }));
    const response = await GET(new NextRequest("http://127.0.0.1:3000/api/nope"), ctx("nope"));
    expect(response.status).toBe(404);
  });
});
