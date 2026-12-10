import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, apiDelete, apiGet, apiPost, errorMessage } from "@/lib/api";

function mockFetch(response: Response | Error) {
  const fn = vi.fn(async () => {
    if (response instanceof Error) throw response;
    return response;
  });
  vi.stubGlobal("fetch", fn);
  return fn;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("api client", () => {
  it("calls the same-origin /api path and returns JSON", async () => {
    const fetch = mockFetch(Response.json({ ok: true }));
    await expect(apiGet("/monitors")).resolves.toEqual({ ok: true });
    expect(fetch).toHaveBeenCalledWith("/api/monitors", expect.objectContaining({ method: "GET" }));
  });

  it("sends JSON bodies", async () => {
    const fetch = mockFetch(Response.json({ id: 1 }, { status: 201 }));
    await apiPost("/monitors", { name: "x" });
    const init = fetch.mock.calls[0] as unknown as [string, RequestInit];
    expect(init[1].body).toBe('{"name":"x"}');
    expect((init[1].headers as Record<string, string>)["content-type"]).toBe("application/json");
  });

  it("handles 204 No Content", async () => {
    mockFetch(new Response(null, { status: 204 }));
    await expect(apiDelete("/monitors/1")).resolves.toBeUndefined();
  });

  it("turns backend errors into ApiError with code and field messages", async () => {
    mockFetch(
      Response.json(
        {
          detail: "Invalid request",
          code: "validation_error",
          errors: [{ field: "name", message: "Name is required" }, { bogus: true }],
        },
        { status: 422 },
      ),
    );
    const error = await apiPost("/monitors", {}).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    const apiError = error as ApiError;
    expect([apiError.status, apiError.code, apiError.message]).toEqual([
      422,
      "validation_error",
      "Invalid request",
    ]);
    expect(apiError.fieldMessage("name")).toBe("Name is required");
    expect(apiError.fieldErrors).toHaveLength(1);
  });

  it("survives non-JSON error bodies", async () => {
    mockFetch(new Response("Bad gateway", { status: 502 }));
    const error = (await apiGet("/x").catch((e: unknown) => e)) as ApiError;
    expect(error.message).toBe("Request failed (502)");
  });

  it("gives a friendly message when the server cannot be reached", async () => {
    mockFetch(new TypeError("fetch failed"));
    const error = await apiGet("/x").catch((e: unknown) => e);
    expect(errorMessage(error)).toBe("Could not reach the server. Is it running?");
    expect(errorMessage(new Error("internal detail"))).toBe("Something went wrong.");
  });
});

describe("errorMessage", () => {
  it("includes per-field reasons from validation errors", () => {
    const error = new ApiError(422, "Invalid request", "validation_error", [
      { field: "name", message: "String should have at least 1 character" },
    ]);
    expect(errorMessage(error)).toBe(
      "Invalid request (name: String should have at least 1 character)",
    );
    expect(errorMessage(new ApiError(409, "A check is already running"))).toBe(
      "A check is already running",
    );
  });
});
