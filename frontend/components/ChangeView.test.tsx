// @vitest-environment jsdom

import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ChangeView, ObservationView } from "@/components/ChangeView";
import { fakeApi, json } from "@/test-utils/fakeApi";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("ChangeView and ObservationView", () => {
  it("show 'not found' for a 404, whatever its message", async () => {
    fakeApi({
      "GET /changes/5": () => json({ detail: "Gone", code: "not_found" }, 404),
      "GET /observations/5": () => json({ detail: "Gone", code: "not_found" }, 404),
    });
    render(<ChangeView id="5" />);
    expect(await screen.findByText("Change not found")).toBeTruthy();
    cleanup();
    render(<ObservationView id="5" />);
    expect(await screen.findByText("Saved version not found")).toBeTruthy();
  });

  it("show a retryable error for other failures", async () => {
    fakeApi({ "GET /changes/5": () => json({ detail: "Backend unavailable" }, 502) });
    render(<ChangeView id="5" />);
    expect(await screen.findByText(/Backend unavailable/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Retry" })).toBeTruthy();
  });

  it("reject malformed ids without calling the API", () => {
    const api = fakeApi({});
    render(<ChangeView id="1;drop" />);
    expect(screen.getByText("Change not found")).toBeTruthy();
    expect(api.fetch).not.toHaveBeenCalled();
  });
});
