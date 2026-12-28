// @vitest-environment jsdom

import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { MonitorList } from "@/components/MonitorList";
import { CONFIG, fakeApi, json, monitor, page } from "@/test-utils/fakeApi";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("MonitorList", () => {
  it("shows an explanation and a call to action when there are no monitors", async () => {
    fakeApi({ "GET /monitors": () => json(page([])), "GET /config": () => json(CONFIG) });
    render(<MonitorList />);
    expect(await screen.findByText("No monitors yet")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Add your first monitor" })).toBeTruthy();
  });

  it("lists monitors with status, pause state, and link to details", async () => {
    fakeApi({
      "GET /monitors": () =>
        json(
          page([
            monitor(),
            monitor({
              id: 2,
              name: "Docs <b>",
              last_status: "failed",
              is_active: false,
              next_check_at: null,
            }),
          ]),
        ),
      "GET /config": () => json(CONFIG),
    });
    render(<MonitorList />);
    const link = await screen.findByRole("link", { name: "Docs <b>" });
    expect(link.getAttribute("href")).toBe("/monitors/2");
    const row = link.closest("tr")!;
    expect(within(row).getByText("Failed")).toBeTruthy();
    expect(within(row).getAllByText("Paused").length).toBeGreaterThan(0);
    expect(within(row).getByText("1 hour")).toBeTruthy();
  });

  it("marks a next check that is a retry", async () => {
    fakeApi({
      "GET /monitors": () =>
        json(
          page([
            monitor({ last_status: "failed", retry_attempt: 2 }),
            monitor({ id: 2, name: "Other" }),
          ]),
        ),
      "GET /config": () => json(CONFIG),
    });
    render(<MonitorList />);
    const retrying = (await screen.findByRole("link", { name: "News" })).closest("tr")!;
    expect(within(retrying).getByText("(retry 2)")).toBeTruthy();
    const other = screen.getByRole("link", { name: "Other" }).closest("tr")!;
    expect(within(other).queryByText(/retry/)).toBeNull();
  });

  it("shows an error with a working Retry button", async () => {
    let fail = true;
    fakeApi({
      "GET /monitors": () =>
        fail ? json({ detail: "Backend unavailable" }, 502) : json(page([monitor()])),
      "GET /config": () => json(CONFIG),
    });
    render(<MonitorList />);
    expect(await screen.findByText(/Backend unavailable/)).toBeTruthy();
    fail = false;
    screen.getByRole("button", { name: "Retry" }).click();
    expect(await screen.findByRole("link", { name: "News" })).toBeTruthy();
  });

  it("warns when automatic checks are turned off", async () => {
    fakeApi({
      "GET /monitors": () => json(page([monitor()])),
      "GET /config": () => json({ ...CONFIG, scheduler_enabled: false }),
    });
    render(<MonitorList />);
    expect(await screen.findByText(/Automatic checks are turned off/)).toBeTruthy();
  });
});

describe("MonitorList background refresh", () => {
  it("keeps showing monitors when a refresh fails, then recovers", async () => {
    let fail = false;
    fakeApi({
      "GET /monitors": () =>
        fail ? json({ detail: "Backend unavailable" }, 502) : json(page([monitor()])),
      "GET /config": () => json(CONFIG),
    });
    render(<MonitorList />);
    await screen.findByRole("link", { name: "News" });

    fail = true;
    document.dispatchEvent(new Event("visibilitychange")); // triggers a refresh
    expect(await screen.findByText(/Could not refresh \(Backend unavailable\)/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "News" })).toBeTruthy();

    fail = false;
    document.dispatchEvent(new Event("visibilitychange"));
    await waitFor(() => expect(screen.queryByText(/Could not refresh/)).toBeNull());
  });
});
